-- Dokim declarative subtree verification rules and corroboration check queue (OMNI-126).
--
-- public.dokim_subtree_rules stores declarative zero-agentic verification rules attached to Soul
-- Tree subtree slugs (e.g. 'physical/movement', 'physical'). Task-level tasks.verification takes
-- precedence; otherwise Dokim resolves the most-specific enabled subtree rule along the task's
-- Soul Tree ancestry.
--
-- public.dokim_checks tracks pending and completed corroboration checks for task completions.
-- provider_id is a logical text identifier (no FK to public.plugin_configs) so both registered
-- plugins and built-in non-plugin verifiers work without cross-migration schema coupling.
--
-- Fully schema-qualified and idempotent so re-running under search_path = '' is safe.

CREATE TABLE IF NOT EXISTS public.dokim_subtree_rules (
    id           BIGSERIAL   PRIMARY KEY,
    owner_id     INTEGER     NOT NULL DEFAULT 1 REFERENCES public.users(id),
    subtree_slug TEXT        NOT NULL CHECK (length(btrim(subtree_slug)) > 0),
    name         TEXT        NOT NULL CHECK (length(btrim(name)) > 0),
    enabled      BOOLEAN     NOT NULL DEFAULT TRUE,
    priority     INTEGER     NOT NULL DEFAULT 100,
    rule         JSONB       NOT NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (owner_id, subtree_slug, name)
);

CREATE INDEX IF NOT EXISTS idx_dokim_subtree_rules_owner_slug
    ON public.dokim_subtree_rules (owner_id, subtree_slug, priority, id)
    WHERE enabled = TRUE;

DO $$
BEGIN
  IF to_regclass('public.task_completions') IS NOT NULL
     AND to_regclass('public.dokim_assessments') IS NOT NULL THEN
    CREATE TABLE IF NOT EXISTS public.dokim_checks (
        id            BIGSERIAL   PRIMARY KEY,
        owner_id      INTEGER     NOT NULL DEFAULT 1 REFERENCES public.users(id),
        task_id       INTEGER     NOT NULL REFERENCES public.tasks(id) ON DELETE CASCADE,
        completion_id INTEGER     REFERENCES public.task_completions(id) ON DELETE CASCADE,
        provider_id   TEXT,
        window_start  TIMESTAMPTZ NOT NULL,
        window_end    TIMESTAMPTZ NOT NULL,
        status        TEXT        NOT NULL DEFAULT 'pending'
                                  CHECK (status IN ('pending', 'verified', 'failed', 'expired', 'skipped')),
        attempts      INTEGER     NOT NULL DEFAULT 0,
        max_attempts  INTEGER     NOT NULL DEFAULT 12,
        next_run_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        last_error    TEXT,
        assessment_id BIGINT      REFERENCES public.dokim_assessments(id) ON DELETE SET NULL,
        rule_snapshot JSONB       NOT NULL DEFAULT '{}'::jsonb,
        created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        updated_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
    );

    CREATE UNIQUE INDEX IF NOT EXISTS idx_dokim_checks_pending_completion
        ON public.dokim_checks (owner_id, completion_id)
        WHERE completion_id IS NOT NULL AND status = 'pending';

    CREATE INDEX IF NOT EXISTS idx_dokim_checks_queue
        ON public.dokim_checks (owner_id, status, next_run_at);

    CREATE INDEX IF NOT EXISTS idx_dokim_checks_task
        ON public.dokim_checks (task_id, status);
  END IF;
END $$;
