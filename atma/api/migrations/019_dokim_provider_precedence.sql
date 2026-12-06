-- Cross-provider entity resolution and Dokim provider precedence registry (OMNI-143).
--
-- public.dokim_provider_precedence ranks telemetry providers per (owner_id, subtree_slug,
-- record_type), where subtree_slug = '*' is the owner's default and record_type = '*' applies
-- across all canonical signal types.
--
-- public.plugin_records.entity_group_key optionally stores a cross-provider entity resolution
-- key linking multiple provider observations of the same physical event (e.g. WHOOP + Apple
-- Health recording the same workout).
--
-- Note: 018 is reserved for dokim-gym.
-- Fully schema-qualified and idempotent so re-running under search_path = '' is safe.

CREATE TABLE IF NOT EXISTS public.dokim_provider_precedence (
    id           BIGSERIAL   PRIMARY KEY,
    owner_id     INTEGER     NOT NULL DEFAULT 1 REFERENCES public.users(id),
    subtree_slug TEXT        NOT NULL DEFAULT '*' CHECK (length(btrim(subtree_slug)) > 0),
    record_type  TEXT        NOT NULL DEFAULT '*' CHECK (length(btrim(record_type)) > 0),
    providers    TEXT[]      NOT NULL CHECK (cardinality(providers) > 0),
    mode         TEXT        NOT NULL DEFAULT 'fallback' CHECK (mode IN ('fallback', 'strict')),
    enabled      BOOLEAN     NOT NULL DEFAULT TRUE,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (owner_id, subtree_slug, record_type)
);

CREATE INDEX IF NOT EXISTS idx_dokim_provider_precedence_lookup
    ON public.dokim_provider_precedence (owner_id, subtree_slug, record_type)
    WHERE enabled = TRUE;

DO $$
BEGIN
  IF to_regclass('public.plugin_records') IS NOT NULL THEN
    ALTER TABLE public.plugin_records
      ADD COLUMN IF NOT EXISTS entity_group_key TEXT;

    CREATE INDEX IF NOT EXISTS idx_plugin_records_entity_group
      ON public.plugin_records (owner_id, record_type, entity_group_key)
      WHERE entity_group_key IS NOT NULL;
  END IF;
END $$;
