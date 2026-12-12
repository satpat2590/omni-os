-- Verification rule versioning (OMNI-184): an edit to a task's Dokim verification spec, or to a
-- subtree rule's clauses, appends an immutable version instead of only overwriting the live row.
-- `version` orders the versions, `supersedes` points at the version this one replaces, and
-- `reporter` names who supplied it. Identical content reuses the current version, so a replay
-- does not fork history. Existing specs are backfilled as version 1.
--
-- Reversible by dropping `public.dokim_rule_versions`, the `verification_version` / `version`
-- columns, and `public.dokim_rule_versions_are_immutable`. Nothing here rewrites or deletes a
-- stored spec. Assessments stay append-only, so this file does not edit them; writers cite the
-- version on new rows.

CREATE TABLE IF NOT EXISTS public.dokim_rule_versions (
    id               uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
    scope            text        NOT NULL CHECK (scope IN ('task', 'subtree')),
    task_id          integer     REFERENCES public.tasks(id) ON DELETE CASCADE,
    subtree_rule_id  bigint,
    owner_id         integer     NOT NULL DEFAULT 1,
    version          integer     NOT NULL CHECK (version >= 1),
    supersedes       uuid,
    reporter         text,
    spec             jsonb,
    content_hash     text        NOT NULL,
    created_at       timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT dokim_rule_versions_scope_chk CHECK (
        (scope = 'task' AND task_id IS NOT NULL AND subtree_rule_id IS NULL)
        OR (scope = 'subtree' AND subtree_rule_id IS NOT NULL AND task_id IS NULL)
    )
);

CREATE UNIQUE INDEX IF NOT EXISTS dokim_rule_versions_task_version_idx
    ON public.dokim_rule_versions (task_id, version) WHERE scope = 'task';
CREATE UNIQUE INDEX IF NOT EXISTS dokim_rule_versions_subtree_version_idx
    ON public.dokim_rule_versions (subtree_rule_id, version) WHERE scope = 'subtree';
CREATE INDEX IF NOT EXISTS dokim_rule_versions_task_idx
    ON public.dokim_rule_versions (task_id, version DESC) WHERE scope = 'task';
CREATE INDEX IF NOT EXISTS dokim_rule_versions_subtree_idx
    ON public.dokim_rule_versions (subtree_rule_id, version DESC) WHERE scope = 'subtree';

-- Current pointer for task reads. Null means the task has no live spec (never set, or cleared).
-- History still lives in dokim_rule_versions, including a clear.
ALTER TABLE public.tasks ADD COLUMN IF NOT EXISTS verification_version integer;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'tasks_verification_version_check'
          AND conrelid = 'public.tasks'::regclass
    ) THEN
        ALTER TABLE public.tasks
            ADD CONSTRAINT tasks_verification_version_check
            CHECK (verification_version IS NULL OR verification_version >= 1);
    END IF;
END $$;

-- Subtree rules always carry a spec, so the live pointer is never null. Existing rows become v1.
ALTER TABLE public.dokim_subtree_rules
    ADD COLUMN IF NOT EXISTS version integer NOT NULL DEFAULT 1;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'dokim_subtree_rules_version_check'
          AND conrelid = 'public.dokim_subtree_rules'::regclass
    ) THEN
        ALTER TABLE public.dokim_subtree_rules
            ADD CONSTRAINT dokim_subtree_rules_version_check
            CHECK (version >= 1);
    END IF;
END $$;

-- Backfill. content_hash is md5 of the stored jsonb text; later writes use a sha256 of the
-- normalized spec. Replay compares the spec, not the hash, so a later identical save reuses v1.
-- A database adopted with --baseline may predate tasks.verification (000 was recorded, not run);
-- skip the task backfill until that column exists. owner_id 1 is the installation owner.
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = 'tasks' AND column_name = 'verification'
    ) THEN
        INSERT INTO public.dokim_rule_versions
            (scope, task_id, owner_id, version, reporter, spec, content_hash)
        SELECT 'task', id, 1, 1, 'backfill', verification,
               'md5:' || md5(verification::text)
        FROM public.tasks
        WHERE verification IS NOT NULL
        ON CONFLICT DO NOTHING;
    END IF;
END $$;

INSERT INTO public.dokim_rule_versions
    (scope, subtree_rule_id, owner_id, version, reporter, spec, content_hash)
SELECT 'subtree', id, owner_id, 1, 'backfill', rule,
       'md5:' || md5(rule::text)
FROM public.dokim_subtree_rules
ON CONFLICT DO NOTHING;

-- Point tasks at v1 without touching updated_at. Only fill a null pointer, so a recovery
-- re-run does not rewind a newer version.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = 'tasks' AND column_name = 'verification'
    ) THEN
        RETURN;
    END IF;
    IF EXISTS (
        SELECT 1 FROM pg_trigger
        WHERE tgname = 'update_tasks_updated_at' AND tgrelid = 'public.tasks'::regclass
          AND NOT tgisinternal
    ) THEN
        ALTER TABLE public.tasks DISABLE TRIGGER update_tasks_updated_at;
    END IF;
    UPDATE public.tasks
       SET verification_version = 1
     WHERE verification IS NOT NULL
       AND verification_version IS NULL;
    IF EXISTS (
        SELECT 1 FROM pg_trigger
        WHERE tgname = 'update_tasks_updated_at' AND tgrelid = 'public.tasks'::regclass
          AND NOT tgisinternal
    ) THEN
        ALTER TABLE public.tasks ENABLE TRIGGER update_tasks_updated_at;
    END IF;
END $$;

CREATE OR REPLACE FUNCTION public.dokim_rule_versions_are_immutable() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'dokim_rule_versions is append-only: record a new version instead of editing %', OLD.id
        USING ERRCODE = 'integrity_constraint_violation';
END $$;

DROP TRIGGER IF EXISTS dokim_rule_versions_append_only ON public.dokim_rule_versions;
CREATE TRIGGER dokim_rule_versions_append_only
    BEFORE UPDATE ON public.dokim_rule_versions
    FOR EACH ROW EXECUTE FUNCTION public.dokim_rule_versions_are_immutable();
