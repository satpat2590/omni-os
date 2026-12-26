-- Rhythm jobs derived from listening telemetry already in raga.*.
-- Independent of ingest: a job reads plays and playback samples; it never calls a provider.
-- Hook candidates are local outputs for a later Atma card. Default rhythm runs write none.

create table if not exists raga.rhythm_runs (
    id             bigserial   primary key,
    provider       text        not null,
    job            text        not null,
    day            date,
    started_at     timestamptz not null default now(),
    finished_at    timestamptz,
    rows_written   integer     not null default 0,
    hooks_enabled  boolean     not null default false,
    hook_rows      integer     not null default 0,
    ok             boolean,
    error          text,
    notes          jsonb       not null default '[]'::jsonb
);

create table if not exists raga.rhythm_days (
    provider         text        not null,
    day              date        not null,
    plays            integer     not null,
    listened_ms      bigint      not null,
    distinct_items   integer     not null,
    sessions         integer     not null,
    first_played_at  timestamptz,
    last_played_at   timestamptz,
    computed_at      timestamptz not null default now(),
    primary key (provider, day)
);

create table if not exists raga.rhythm_sessions (
    provider         text        not null,
    session_no       integer     not null,
    first_played_at  timestamptz not null,
    last_played_at   timestamptz not null,
    plays            integer     not null,
    listened_ms      bigint      not null,
    distinct_items   integer     not null,
    computed_at      timestamptz not null default now(),
    primary key (provider, session_no)
);

create table if not exists raga.rhythm_completion (
    provider    text        not null,
    day         date        not null,
    segments    integer     not null,
    completed   integer     not null,
    skipped     integer     not null,
    unknown     integer     not null,
    computed_at timestamptz not null default now(),
    primary key (provider, day)
);

create table if not exists raga.hook_candidates (
    id         bigserial   primary key,
    run_id     bigint      not null references raga.rhythm_runs (id),
    provider   text        not null,
    kind       text        not null,
    node_hint  text,
    evidence   jsonb       not null,
    created_at timestamptz not null default now()
);
create index if not exists raga_hook_candidates_run on raga.hook_candidates (run_id);
