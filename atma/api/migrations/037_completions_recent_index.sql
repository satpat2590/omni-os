-- Check-in history reads the newest completions first. Without an index in that order, each page
-- sorts every completion ever recorded.
--
-- Guarded like 005: a database adopted with --baseline may predate task_completions.
DO $$
BEGIN
  IF to_regclass('public.task_completions') IS NOT NULL THEN
    CREATE INDEX IF NOT EXISTS task_completions_recent_idx
        ON public.task_completions (completed_at DESC, id DESC);
  END IF;
END $$;
