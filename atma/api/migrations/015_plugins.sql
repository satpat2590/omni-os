-- Standalone Atma & Omni-projected plugin subsystem (OMNI-128).
--
-- public.plugin_configs is the single canonical provider registry in the Atma database
-- (read by Dokim when enabled AND dokim_registered). Secrets are never stored here:
-- credentials are resolved at runtime from ~/.config/omni/*.env via omni-svc.
--
-- Fully schema-qualified and idempotent so re-running under search_path = '' is safe.

CREATE TABLE IF NOT EXISTS public.plugin_configs (
    owner_id           INTEGER     NOT NULL DEFAULT 1 REFERENCES public.users(id),
    plugin_id          TEXT        NOT NULL CHECK (length(btrim(plugin_id)) > 0),
    enabled            BOOLEAN     NOT NULL DEFAULT FALSE,
    managed_by         TEXT        NOT NULL DEFAULT 'atma' CHECK (managed_by IN ('atma', 'omni')),
    dokim_registered   BOOLEAN     NOT NULL DEFAULT FALSE,
    atma_compat        JSONB       NOT NULL DEFAULT '{}'::jsonb,
    streams            TEXT[]      NOT NULL DEFAULT '{}'::text[],
    poll_schedule      TEXT,
    options            JSONB       NOT NULL DEFAULT '{}'::jsonb,
    cursor             JSONB       NOT NULL DEFAULT '{}'::jsonb,
    last_health_status TEXT,
    last_health_detail TEXT,
    last_health_at     TIMESTAMPTZ,
    last_sync_status   TEXT,
    last_sync_at       TIMESTAMPTZ,
    last_sync_error    TEXT,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (owner_id, plugin_id)
);

CREATE TABLE IF NOT EXISTS public.plugin_records (
    id           BIGSERIAL   PRIMARY KEY,
    owner_id     INTEGER     NOT NULL DEFAULT 1 REFERENCES public.users(id),
    plugin_id    TEXT        NOT NULL CHECK (length(btrim(plugin_id)) > 0),
    stream       TEXT        NOT NULL CHECK (length(btrim(stream)) > 0),
    external_id  TEXT        NOT NULL CHECK (length(btrim(external_id)) > 0),
    record_type  TEXT        NOT NULL CHECK (length(btrim(record_type)) > 0),
    observed_at  TIMESTAMPTZ NOT NULL,
    ended_at     TIMESTAMPTZ,
    normalized   JSONB       NOT NULL DEFAULT '{}'::jsonb,
    raw          JSONB       NOT NULL DEFAULT '{}'::jsonb,
    content_hash TEXT        NOT NULL CHECK (length(btrim(content_hash)) > 0),
    ingested_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (owner_id, plugin_id, external_id)
);

CREATE INDEX IF NOT EXISTS idx_plugin_records_owner_plugin_type_obs
    ON public.plugin_records (owner_id, plugin_id, record_type, observed_at DESC);

CREATE TABLE IF NOT EXISTS public.plugin_sync_runs (
    id               BIGSERIAL   PRIMARY KEY,
    owner_id         INTEGER     NOT NULL DEFAULT 1 REFERENCES public.users(id),
    plugin_id        TEXT        NOT NULL CHECK (length(btrim(plugin_id)) > 0),
    managed_by       TEXT        NOT NULL DEFAULT 'atma' CHECK (managed_by IN ('atma', 'omni')),
    started_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    ended_at         TIMESTAMPTZ,
    status           TEXT        NOT NULL CHECK (status IN ('running', 'ok', 'failed')),
    records_pulled   INTEGER     NOT NULL DEFAULT 0,
    records_upserted INTEGER     NOT NULL DEFAULT 0,
    error            TEXT
);

CREATE INDEX IF NOT EXISTS idx_plugin_sync_runs_owner_plugin_started
    ON public.plugin_sync_runs (owner_id, plugin_id, started_at DESC);
