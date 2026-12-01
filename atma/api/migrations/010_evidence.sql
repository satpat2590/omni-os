-- Evidence for completion proof: what Dokim grades. A row is a pointer, a content hash, and
-- metadata; media bytes live in object storage at `uri`, never in Postgres.
--
-- kind: file, image, audio, video, text, or telemetry. Telemetry (a wearable's heart rate, a
--   workout's duration) needs no file: its signal is in `meta` (duration, instrument, device,
--   metric, value, window, external_id).
-- content_hash: binds a verdict to exact bytes, for example 'sha256:<hex>'.
-- source: who supplied it (an upload, a device sync, an agent).
-- state: 'accepted' on arrival; a later review may change it. Nothing else about a row changes:
--   the trigger below keeps the recorded evidence immutable, so a verdict made on it stays valid.
--
-- completion_evidence links evidence to the completions it supports, many to many. Deleting either
-- side removes the link; deleting a task keeps its evidence and clears task_id.
CREATE TABLE IF NOT EXISTS public.evidence (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    task_id integer REFERENCES public.tasks(id) ON DELETE SET NULL,
    owner_id integer NOT NULL,
    kind text NOT NULL CHECK (kind IN ('file', 'image', 'audio', 'video', 'text', 'telemetry')),
    mime text,
    size_bytes bigint CHECK (size_bytes >= 0),
    content_hash text,
    uri text,
    meta jsonb NOT NULL DEFAULT '{}'::jsonb,
    source text NOT NULL,
    state text NOT NULL DEFAULT 'accepted',
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS evidence_task_idx ON public.evidence(task_id);
CREATE INDEX IF NOT EXISTS evidence_owner_created_idx ON public.evidence(owner_id, created_at);

-- Guarded like 005: a database adopted with --baseline may predate task_completions.
DO $$
BEGIN
  IF to_regclass('public.task_completions') IS NOT NULL THEN
    CREATE TABLE IF NOT EXISTS public.completion_evidence (
        completion_id integer NOT NULL REFERENCES public.task_completions(id) ON DELETE CASCADE,
        evidence_id uuid NOT NULL REFERENCES public.evidence(id) ON DELETE CASCADE,
        PRIMARY KEY (completion_id, evidence_id)
    );
    CREATE INDEX IF NOT EXISTS completion_evidence_evidence_idx ON public.completion_evidence(evidence_id);
  END IF;
END $$;

-- Only state may change, and task_id only to NULL (its task was deleted).
CREATE OR REPLACE FUNCTION public.evidence_is_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF (NEW.id, NEW.owner_id, NEW.kind, NEW.mime, NEW.size_bytes, NEW.content_hash, NEW.uri, NEW.meta,
        NEW.source, NEW.created_at)
       IS DISTINCT FROM
       (OLD.id, OLD.owner_id, OLD.kind, OLD.mime, OLD.size_bytes, OLD.content_hash, OLD.uri, OLD.meta,
        OLD.source, OLD.created_at)
       OR (NEW.task_id IS DISTINCT FROM OLD.task_id AND NEW.task_id IS NOT NULL) THEN
        RAISE EXCEPTION 'evidence is append-only: record new evidence instead of editing %', OLD.id
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS evidence_immutable ON public.evidence;
CREATE TRIGGER evidence_immutable BEFORE UPDATE ON public.evidence
    FOR EACH ROW EXECUTE FUNCTION public.evidence_is_immutable();
