-- Evidence external IDs: the identity an outside system gives the thing that was observed (a
-- wearable's workout ID, a run's activity ID). One observed thing is one evidence row per owner and
-- source, so a retried, replayed or second-agent report of the same workout finds the row it made
-- before instead of adding another. `source` names the instrument or service (whoop, apple_health,
-- strava), not the channel that delivered it, so a device verifier and an agent reporting the same
-- workout meet on the same key.
--
-- External IDs are immutable like the rest of the row, so 010's trigger is replaced to cover them.
ALTER TABLE public.evidence ADD COLUMN IF NOT EXISTS external_id text;
ALTER TABLE public.evidence DROP CONSTRAINT IF EXISTS evidence_external_id_check;
ALTER TABLE public.evidence ADD CONSTRAINT evidence_external_id_check
    CHECK (external_id IS NULL OR length(external_id) BETWEEN 1 AND 200);
CREATE UNIQUE INDEX IF NOT EXISTS evidence_external_idx
    ON public.evidence(owner_id, source, external_id) WHERE external_id IS NOT NULL;

CREATE OR REPLACE FUNCTION public.evidence_is_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF (NEW.id, NEW.owner_id, NEW.kind, NEW.mime, NEW.size_bytes, NEW.content_hash, NEW.uri, NEW.meta,
        NEW.source, NEW.external_id, NEW.created_at)
       IS DISTINCT FROM
       (OLD.id, OLD.owner_id, OLD.kind, OLD.mime, OLD.size_bytes, OLD.content_hash, OLD.uri, OLD.meta,
        OLD.source, OLD.external_id, OLD.created_at)
       OR (NEW.task_id IS DISTINCT FROM OLD.task_id AND NEW.task_id IS NOT NULL) THEN
        RAISE EXCEPTION 'evidence is append-only: record new evidence instead of editing %', OLD.id
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NEW;
END $$;
