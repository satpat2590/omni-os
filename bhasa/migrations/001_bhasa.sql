-- Bhasa: deterministic, self-hostable language and linguistics learning domain.
-- Bhasa owns the `bhasa` schema. It never references core's `plugins` tables or Atma's database.
-- Verified stage progression remains owned by Atma Dokim Exams.

create schema if not exists bhasa;

create table if not exists bhasa.schema_migrations (
    version    text        primary key,
    applied_at timestamptz not null default now()
);

-- Installed declarative language packs.
create table if not exists bhasa.packs (
    pack_id      text        primary key,
    locale       text        not null,
    version      text        not null,
    content_hash text        not null,
    title        text        not null,
    manifest     jsonb       not null default '{}'::jsonb,
    installed_at timestamptz not null default now(),
    updated_at   timestamptz not null default now()
);

-- Learning items belonging to a pack.
create table if not exists bhasa.items (
    pack_id        text        not null references bhasa.packs(pack_id) on delete cascade,
    item_id        text        not null,
    kind           text        not null check (kind in ('script', 'radical', 'vocab', 'morphology', 'cloze', 'passage', 'audio')),
    level          text        not null default 'beginner',
    soul_tree_node text,
    payload        jsonb       not null default '{}'::jsonb,
    updated_at     timestamptz not null default now(),
    primary key (pack_id, item_id)
);
create index if not exists bhasa_items_pack_kind_level
    on bhasa.items (pack_id, kind, level);

-- Per-owner FSRS spaced-repetition state.
create table if not exists bhasa.fsrs_state (
    owner_id       text             not null default 'default',
    pack_id        text             not null,
    item_id        text             not null,
    modality       text             not null,
    stability      double precision not null default 0.0,
    difficulty     double precision not null default 5.0,
    reps           integer          not null default 0 check (reps >= 0),
    lapses         integer          not null default 0 check (lapses >= 0),
    state          text             not null default 'new' check (state in ('new', 'learning', 'review', 'relearning')),
    last_review_at timestamptz,
    due_at         timestamptz      not null default now(),
    updated_at     timestamptz      not null default now(),
    primary key (owner_id, pack_id, item_id, modality),
    foreign key (pack_id, item_id) references bhasa.items(pack_id, item_id) on delete cascade
);
create index if not exists bhasa_fsrs_due
    on bhasa.fsrs_state (owner_id, pack_id, due_at);

-- Study sessions enacted through Bhasa (optionally linked to a Dharma task ID).
create table if not exists bhasa.sessions (
    session_id    text        primary key,
    owner_id      text        not null default 'default',
    pack_id       text        not null references bhasa.packs(pack_id) on delete restrict,
    dharma_task_id bigint,
    modality      text        not null,
    started_at    timestamptz not null default now(),
    finished_at   timestamptz,
    item_count    integer     not null default 0 check (item_count >= 0),
    correct_count integer     not null default 0 check (correct_count >= 0),
    meta          jsonb       not null default '{}'::jsonb
);
create index if not exists bhasa_sessions_owner_started
    on bhasa.sessions (owner_id, started_at desc);

-- Append-only graded attempts capturing structured error signals.
create table if not exists bhasa.attempts (
    attempt_id     bigserial   primary key,
    session_id     text        not null references bhasa.sessions(session_id) on delete cascade,
    owner_id       text        not null default 'default',
    pack_id        text        not null,
    item_id        text        not null,
    modality       text        not null,
    prompt_variant text        not null default 'default',
    expected       text,
    response       text,
    correct        boolean     not null,
    rating         smallint    check (rating is null or rating between 1 and 4),
    hint_used      boolean     not null default false,
    latency_ms     integer     check (latency_ms is null or latency_ms >= 0),
    error_tags     text[]      not null default '{}',
    confused_with  text,
    created_at     timestamptz not null default now(),
    foreign key (pack_id, item_id) references bhasa.items(pack_id, item_id) on delete restrict
);
create index if not exists bhasa_attempts_owner_pack_created
    on bhasa.attempts (owner_id, pack_id, created_at desc);

-- Focus targets pinned by the learner, the Atma Guiding Agent, or Bhasa heuristics.
create table if not exists bhasa.focus_pins (
    pin_id      bigserial   primary key,
    owner_id    text        not null default 'default',
    pack_id     text        not null references bhasa.packs(pack_id) on delete cascade,
    target_kind text        not null check (target_kind in ('item', 'error_tag', 'grammar', 'level', 'modality')),
    target_id   text        not null,
    reason      text        not null default '',
    source      text        not null default 'owner' check (source in ('owner', 'guide', 'system')),
    active      boolean     not null default true,
    created_at  timestamptz not null default now(),
    resolved_at timestamptz
);
create index if not exists bhasa_focus_pins_active
    on bhasa.focus_pins (owner_id, pack_id) where active;

-- Sentences mined from graded readers or immersion material.
create table if not exists bhasa.mined_sentences (
    id             bigserial   primary key,
    owner_id       text        not null default 'default',
    pack_id        text        not null references bhasa.packs(pack_id) on delete cascade,
    source_ref     text        not null default '',
    sentence       text        not null,
    reading        text,
    translation    text,
    target_item_id text,
    created_at     timestamptz not null default now()
);

-- Aggregate modality accuracy view for diagnostics.
create or replace view bhasa.error_diagnostics as
select
    owner_id,
    pack_id,
    modality,
    count(*)::integer                                                    as total_attempts,
    sum(case when correct then 1 else 0 end)::integer                    as correct_attempts,
    sum(case when hint_used then 1 else 0 end)::integer                  as hint_attempts,
    round(
        100.0 * sum(case when correct then 1 else 0 end) / nullif(count(*), 0),
        1
    )                                                                    as accuracy,
    max(created_at)                                                      as last_attempt_at
from bhasa.attempts
group by owner_id, pack_id, modality;
