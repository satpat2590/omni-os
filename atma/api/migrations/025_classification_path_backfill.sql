-- Backfill the display path in classification snapshots whose tag_id was stored without one.
-- Earlier manual accepts and tag choices linked the tag but left classification.path empty.
-- Idempotent: only rows with a valid tag_id and no path are touched.
--
-- A database adopted with --baseline can have old tasks/users tables without the Soul Tree
-- tables, so check for the tables and the classification column before touching anything.
DO $$
BEGIN
  IF to_regclass('public.tasks') IS NOT NULL THEN
    IF to_regclass('public.tags') IS NOT NULL THEN
      IF EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = 'tasks' AND column_name = 'classification'
      ) THEN
        EXECUTE $sql$
          WITH RECURSIVE tree AS (
              SELECT id, category, parent_tag_id, ARRAY[name::text] AS path
              FROM public.tags
              WHERE parent_tag_id IS NULL
              UNION ALL
              SELECT child.id, child.category, child.parent_tag_id, tree.path || child.name::text
              FROM public.tags AS child
              JOIN tree ON child.parent_tag_id = tree.id AND child.category = tree.category
          )
          UPDATE public.tasks AS task
          SET classification = jsonb_set(task.classification, '{path}', to_jsonb(tree.path), true)
          FROM tree
          WHERE task.classification IS NOT NULL
            AND task.classification->>'tag_id' ~ '^[0-9]+$'
            AND (
                task.classification->'path' IS NULL
                OR task.classification->'path' = '[]'::jsonb
                OR task.classification->'path' = 'null'::jsonb
            )
            AND tree.id = (task.classification->>'tag_id')::bigint
        $sql$;
      END IF;
    END IF;
  END IF;
END $$;
