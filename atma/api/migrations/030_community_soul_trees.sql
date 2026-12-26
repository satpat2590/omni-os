-- Multi-tree Dharma mapping and node-identity persistence for Community Soul Trees (OMNI-214, OMNI-167).
--
-- Fully schema-qualified and idempotent so re-running under search_path = '' is safe.
-- Never alters public.task_completions ("book credit once").

DO $$
BEGIN
  IF to_regclass('public.tags') IS NOT NULL THEN
    ALTER TABLE public.tags
        ADD COLUMN IF NOT EXISTS tree_id TEXT NOT NULL DEFAULT 'omni-soul-tree',
        ADD COLUMN IF NOT EXISTS node_id TEXT,
        ADD COLUMN IF NOT EXISTS retired_at TIMESTAMPTZ;

    -- Backfill canonical <category>/<slug1>/... node_id for legacy rows whose derived
    -- (tree_id, node_id) is unique among existing non-retired tags.
    WITH RECURSIVE tag_paths AS (
        SELECT
            t.id,
            t.tree_id,
            lower(btrim(t.category)) AS category,
            TRIM(BOTH '-' FROM regexp_replace(lower(btrim(t.name)), '[^a-z0-9]+', '-', 'g')) AS slug_path
        FROM public.tags t
        WHERE t.parent_tag_id IS NULL
          AND t.category IS NOT NULL
          AND btrim(t.category) <> ''
        UNION ALL
        SELECT
            c.id,
            c.tree_id,
            tp.category,
            tp.slug_path || '/' || TRIM(BOTH '-' FROM regexp_replace(lower(btrim(c.name)), '[^a-z0-9]+', '-', 'g'))
        FROM public.tags c
        JOIN tag_paths tp ON c.parent_tag_id = tp.id
    ),
    candidates AS (
        SELECT
            id,
            tree_id,
            category || '/' || slug_path AS derived_node_id
        FROM tag_paths
        WHERE slug_path <> ''
          AND slug_path NOT LIKE '%/'
          AND slug_path NOT LIKE '/%'
          AND slug_path NOT LIKE '%//%'
    ),
    unique_candidates AS (
        SELECT c.id, c.derived_node_id
        FROM candidates c
        JOIN (
            SELECT tree_id, derived_node_id
            FROM candidates
            GROUP BY tree_id, derived_node_id
            HAVING COUNT(*) = 1
        ) u ON u.tree_id = c.tree_id AND u.derived_node_id = c.derived_node_id
    )
    UPDATE public.tags t
    SET node_id = uc.derived_node_id
    FROM unique_candidates uc
    WHERE t.id = uc.id
      AND t.node_id IS NULL
      AND NOT EXISTS (
          SELECT 1
          FROM public.tags existing
          WHERE existing.tree_id = t.tree_id
            AND existing.node_id = uc.derived_node_id
            AND existing.retired_at IS NULL
      );

    CREATE UNIQUE INDEX IF NOT EXISTS idx_tags_tree_node_active_uniq
        ON public.tags (tree_id, node_id)
        WHERE node_id IS NOT NULL AND retired_at IS NULL;

    CREATE INDEX IF NOT EXISTS idx_tags_tree_id
        ON public.tags (tree_id);
  END IF;

  IF to_regclass('public.task_tags') IS NOT NULL THEN
    ALTER TABLE public.task_tags
        ADD COLUMN IF NOT EXISTS tree_id TEXT NOT NULL DEFAULT 'omni-soul-tree',
        ADD COLUMN IF NOT EXISTS tree_version TEXT,
        ADD COLUMN IF NOT EXISTS tree_content_hash TEXT,
        ADD COLUMN IF NOT EXISTS node_id TEXT;

    IF to_regclass('public.tags') IS NOT NULL THEN
      UPDATE public.task_tags tt
      SET tree_id = t.tree_id,
          node_id = COALESCE(tt.node_id, t.node_id)
      FROM public.tags t
      WHERE tt.tag_id = t.id
        AND (tt.node_id IS NULL OR tt.tree_id IS DISTINCT FROM t.tree_id);
    END IF;

    CREATE INDEX IF NOT EXISTS idx_task_tags_tree_id
        ON public.task_tags (tree_id, task_id);
  END IF;

  IF to_regclass('public.dokim_subtree_rules') IS NOT NULL THEN
    ALTER TABLE public.dokim_subtree_rules
        ADD COLUMN IF NOT EXISTS tree_id TEXT NOT NULL DEFAULT 'omni-soul-tree',
        ADD COLUMN IF NOT EXISTS pack_version TEXT;
    CREATE INDEX IF NOT EXISTS idx_dokim_subtree_rules_owner_tree_slug
        ON public.dokim_subtree_rules (owner_id, tree_id, subtree_slug, priority, id)
        WHERE enabled = TRUE;
  END IF;
END $$;
