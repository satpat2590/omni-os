-- Completion attribution: every check-in records whether its credit is trusted, which channel it
-- came through, and which owner-approved connection (006) made it.
--
-- credit_state: 'unverified' until Dokim assesses the completion, 'self_verified' when the owner
--   attests it, 'verified' when an assessment accepts its evidence. Dokim's ledger owns the
--   transitions; this column is the current state.
-- source: the channel that recorded it. 'self_report' is the owner's own check-in (the app, the CLI,
--   the owner's API token) and every completion from before this migration; 'mcp' and 'rest' are the
--   connection bridge (atma/mcp/local_server.py).
-- connection_id: the atma_connections row behind an MCP or REST check-in; NULL for the owner.
--
-- Existing rows keep the defaults (unverified / self_report / no connection); nothing is rewritten.
-- A connection is revoked, never deleted, so the foreign key keeps the audit trail intact.
ALTER TABLE IF EXISTS public.task_completions
    ADD COLUMN IF NOT EXISTS credit_state text NOT NULL DEFAULT 'unverified',
    ADD COLUMN IF NOT EXISTS source text NOT NULL DEFAULT 'self_report',
    ADD COLUMN IF NOT EXISTS connection_id uuid REFERENCES public.atma_connections(id);

-- Nested IFs: PL/pgSQL may evaluate both sides of an AND, and the regclass cast fails on a database
-- without task_completions.
DO $$
BEGIN
  IF to_regclass('public.task_completions') IS NOT NULL THEN
    IF NOT EXISTS (
      SELECT 1 FROM pg_constraint
      WHERE conrelid = 'public.task_completions'::regclass AND conname = 'task_completions_credit_state_check'
    ) THEN
      ALTER TABLE public.task_completions ADD CONSTRAINT task_completions_credit_state_check
        CHECK (credit_state IN ('unverified', 'self_verified', 'verified'));
    END IF;
    CREATE INDEX IF NOT EXISTS task_completions_connection_idx
      ON public.task_completions(connection_id) WHERE connection_id IS NOT NULL;
  END IF;
END $$;
