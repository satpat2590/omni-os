-- Omni OS plugin runtime tables in the `omni` database (`plugins` schema).
-- Secrets never live here: credentials are read at runtime from ~/.config/omni/*.env via omni-svc
-- using env var names declared in each plugin's manifest.

create schema if not exists plugins;

create table if not exists plugins.configs (
    plugin_id          text        primary key,
    enabled            boolean     not null default false,
    streams            text[]      not null default '{}',
    poll_schedule      text        not null default 'every 1h',
    storage_config     jsonb       not null default '{"kind": "omni_db"}'::jsonb,
    consumers          text[]      not null default '{}',
    options            jsonb       not null default '{}'::jsonb,
    cursor             jsonb       not null default '{}'::jsonb,
    atma_compat        jsonb       not null default '{}'::jsonb,
    last_health_ok     boolean,
    last_health_status text,
    last_health_detail text,
    last_health_at     timestamptz,
    last_sync_status   text,
    last_sync_at       timestamptz,
    created_at         timestamptz not null default now(),
    updated_at         timestamptz not null default now()
);

create table if not exists plugins.records (
    id            bigserial   primary key,
    plugin_id     text        not null,
    stream        text        not null,
    external_id   text        not null,
    record_type   text        not null,
    observed_at   timestamptz not null,
    ended_at      timestamptz,
    normalized    jsonb       not null default '{}'::jsonb,
    raw           jsonb       not null default '{}'::jsonb,
    content_hash  text        not null,
    synced_at     timestamptz not null default now(),
    unique (plugin_id, external_id)
);

create index if not exists plugin_records_plugin_type_obs
    on plugins.records (plugin_id, record_type, observed_at desc);
create index if not exists plugin_records_observed
    on plugins.records (observed_at desc);

create table if not exists plugins.sync_runs (
    id               bigserial   primary key,
    plugin_id        text        not null,
    status           text        not null check (status in ('running', 'ok', 'failed')),
    started_at       timestamptz not null default now(),
    ended_at         timestamptz,
    records_fetched  integer     not null default 0,
    records_inserted integer     not null default 0,
    records_updated  integer     not null default 0,
    records_skipped  integer     not null default 0,
    sink_summary     jsonb       not null default '{}'::jsonb,
    consumer_results jsonb       not null default '{}'::jsonb,
    error            text
);

create index if not exists plugin_sync_runs_plugin_started
    on plugins.sync_runs (plugin_id, started_at desc);
