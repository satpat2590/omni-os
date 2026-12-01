-- Dokim's assessment ledger: every attempt to verify a completion, append-only and attributable.
--
-- tier: static (rules over the record), dynamic (checks run against evidence), or agentic (a model
--   or agent judged it, with its transcript).
-- policy: the rule set the verdict was made under. actor: who or what decided (a connection, a
--   skill, the owner). skill / skill_version: the grader that ran. inputs: what it was shown
--   (evidence ids and hashes). idempotency_key: one row per decision, so a retried grader adds
--   nothing.
--
-- A completion's credit is decided by its latest assessment (created_at, then id): a later row
-- supersedes an earlier one, and nothing is ever edited. That is how a bad agent verdict is revoked.
-- The verifications table stays for lesson and artifact grading; this ledger owns completion proof.
DO $$
BEGIN
  IF to_regclass('public.task_completions') IS NOT NULL THEN
    CREATE TABLE IF NOT EXISTS public.dokim_assessments (
        id bigserial PRIMARY KEY,
        task_id integer REFERENCES public.tasks(id) ON DELETE CASCADE,
        completion_id integer REFERENCES public.task_completions(id) ON DELETE CASCADE,
        tier text NOT NULL CHECK (tier IN ('static', 'dynamic', 'agentic')),
        policy jsonb NOT NULL,
        actor text NOT NULL,
        skill text,
        skill_version text,
        inputs jsonb,
        verdict text NOT NULL,
        confidence numeric CHECK (confidence >= 0 AND confidence <= 1),
        rationale text,
        transcript jsonb,
        idempotency_key text NOT NULL UNIQUE,
        created_at timestamptz NOT NULL DEFAULT now()
    );
    CREATE INDEX IF NOT EXISTS dokim_assessments_completion_idx
        ON public.dokim_assessments(completion_id, created_at);
    CREATE INDEX IF NOT EXISTS dokim_assessments_task_idx ON public.dokim_assessments(task_id);
  END IF;
END $$;

CREATE OR REPLACE FUNCTION public.dokim_assessments_are_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'dokim_assessments is append-only: record a new assessment to supersede %', OLD.id
        USING ERRCODE = 'integrity_constraint_violation';
END $$;

DO $$
BEGIN
  IF to_regclass('public.dokim_assessments') IS NOT NULL THEN
    DROP TRIGGER IF EXISTS dokim_assessments_append_only ON public.dokim_assessments;
    CREATE TRIGGER dokim_assessments_append_only BEFORE UPDATE ON public.dokim_assessments
        FOR EACH ROW EXECUTE FUNCTION public.dokim_assessments_are_append_only();
  END IF;
END $$;
