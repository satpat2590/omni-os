-- Evidence versioning (OMNI-164): bind Dokim verdicts to the exact immutable evidence version they
-- judged. One observed thing is still one (owner, source, external_id) key, but a correction or a
-- conflicting report now appends a new immutable version instead of being silently dropped against
-- the first one. `version` orders the versions, `supersedes` points at the version this one corrects,
-- and `reporter` names who supplied it, so a correction (same reporter, new content) and a conflict
-- (different reporter, new content) stay distinguishable. Identical replay still finds the existing
-- version, so routine deduplication is unchanged.

ALTER TABLE public.evidence ADD COLUMN IF NOT EXISTS version integer NOT NULL DEFAULT 1;
ALTER TABLE public.evidence ADD COLUMN IF NOT EXISTS supersedes uuid;
ALTER TABLE public.evidence ADD COLUMN IF NOT EXISTS reporter text;

-- One version per (owner, source, external_id) instead of one row; identical content still maps to
-- the same version in utils/evidence.record, so dedup holds across replays.
DROP INDEX IF EXISTS public.evidence_external_idx;
CREATE UNIQUE INDEX IF NOT EXISTS evidence_external_version_idx
    ON public.evidence(owner_id, source, external_id, version) WHERE external_id IS NOT NULL;

-- The new columns are part of the append-only record: a version's order, the version it corrects,
-- and who supplied it never change.
CREATE OR REPLACE FUNCTION public.evidence_is_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF (NEW.id, NEW.owner_id, NEW.kind, NEW.mime, NEW.size_bytes, NEW.content_hash, NEW.uri, NEW.meta,
        NEW.source, NEW.external_id, NEW.version, NEW.supersedes, NEW.reporter, NEW.created_at)
       IS DISTINCT FROM
       (OLD.id, OLD.owner_id, OLD.kind, OLD.mime, OLD.size_bytes, OLD.content_hash, OLD.uri, OLD.meta,
        OLD.source, OLD.external_id, OLD.version, OLD.supersedes, OLD.reporter, OLD.created_at)
       OR (NEW.task_id IS DISTINCT FROM OLD.task_id AND NEW.task_id IS NOT NULL) THEN
        RAISE EXCEPTION 'evidence is append-only: record new evidence instead of editing %', OLD.id
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NEW;
END $$;
