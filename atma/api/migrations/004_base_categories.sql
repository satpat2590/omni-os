-- Base allows only the four Atma roots and unclassified. Instances that need extra categories
-- add a high-numbered migration on their instance branch (e.g. 900_instance_categories.sql).
DO $$
BEGIN
  IF EXISTS (
    SELECT 1 FROM information_schema.columns
    WHERE table_schema = 'public' AND table_name = 'tasks' AND column_name = 'category'
  ) THEN
    ALTER TABLE public.tasks DROP CONSTRAINT IF EXISTS tasks_category_check;
    ALTER TABLE public.tasks ADD CONSTRAINT tasks_category_check
      CHECK (category IN ('mental', 'physical', 'social', 'financial', 'unclassified'))
      NOT VALID;
  END IF;
END $$;
