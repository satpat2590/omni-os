-- Dharma kinds (sprint 6): every task is a task (growth, one-off), a routine (growth on a schedule)
-- or an errand (upkeep with no growth: never linked to the Soul Tree, never awarded points).
--
-- An errand is stored as category 'errand', a state outside the Soul Tree roots like
-- 'unclassified'. `kind` is derived, so it can never disagree with the category or the schedule:
-- a recurring errand ("take the bins out every Tuesday") is still an errand.
--
-- The category check keeps 004's base values plus 'errand', and stays NOT VALID so rows from
-- before 004 keep their old categories. An instance that adds categories re-adds this constraint
-- in its own high-numbered migration, including 'errand'.
DO $$
BEGIN
  IF EXISTS (
    SELECT 1 FROM information_schema.columns
    WHERE table_schema = 'public' AND table_name = 'tasks' AND column_name = 'category'
  ) THEN
    ALTER TABLE public.tasks DROP CONSTRAINT IF EXISTS tasks_category_check;
    ALTER TABLE public.tasks ADD CONSTRAINT tasks_category_check
      CHECK (category IN ('mental', 'physical', 'social', 'financial', 'unclassified', 'errand'))
      NOT VALID;
  END IF;

  IF (SELECT count(*) FROM information_schema.columns
      WHERE table_schema = 'public' AND table_name = 'tasks'
        AND column_name IN ('category', 'routine', 'is_recurring')) = 3
     AND NOT EXISTS (
       SELECT 1 FROM information_schema.columns
       WHERE table_schema = 'public' AND table_name = 'tasks' AND column_name = 'kind'
     ) THEN
    ALTER TABLE public.tasks ADD COLUMN kind text GENERATED ALWAYS AS (
      CASE
        WHEN category = 'errand' THEN 'errand'
        WHEN routine IS NOT NULL OR COALESCE(is_recurring, false) THEN 'routine'
        ELSE 'task'
      END
    ) STORED;
    CREATE INDEX IF NOT EXISTS tasks_active_kind_idx ON public.tasks(kind) WHERE is_active;
  END IF;
END $$;
