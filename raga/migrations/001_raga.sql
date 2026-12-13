-- Raga: listening telemetry and library state from music and audio providers (Spotify first).
-- Raga owns the `raga` schema. It never references core's `plugins` tables or Atma's database:
-- records arrive through `bin/raga ingest` (core's domain-consumer handoff).
-- Every key starts with `provider` so another provider can share the same tables.

create schema if not exists raga;

create table if not exists raga.schema_migrations (
    version    text        primary key,
    applied_at timestamptz not null default now()
);

-- One row per handoff from core.
create table if not exists raga.ingest_runs (
    id          bigserial   primary key,
    provider    text        not null,
    started_at  timestamptz not null default now(),
    finished_at timestamptz,
    received    integer     not null default 0,
    applied     integer     not null default 0,
    ignored     integer     not null default 0,   -- record types Raga does not use (yet)
    rejected    integer     not null default 0,   -- malformed records, skipped so the feed keeps moving
    by_type     jsonb       not null default '{}'::jsonb,
    notes       jsonb       not null default '[]'::jsonb,
    ok          boolean,
    error       text
);

-- Catalog: what the provider says an item is (track, episode, show, audiobook, album).
create table if not exists raga.items (
    provider      text        not null,
    item_type     text        not null,
    item_id       text        not null,
    name          text,
    duration_ms   integer,
    explicit      boolean,
    popularity    integer,
    uri           text,
    artist_ids    text[]      not null default '{}',
    artist_names  text[]      not null default '{}',
    album_id      text,
    album_name    text,
    show_id       text,
    show_name     text,
    publisher     text,
    languages     text[]      not null default '{}',
    release_date  text,
    meta          jsonb       not null default '{}'::jsonb,
    first_seen_at timestamptz not null default now(),
    updated_at    timestamptz not null default now(),
    primary key (provider, item_type, item_id)
);

create table if not exists raga.artists (
    provider      text        not null,
    artist_id     text        not null,
    name          text,
    genres        text[]      not null default '{}',
    popularity    integer,
    followers     integer,
    uri           text,
    first_seen_at timestamptz not null default now(),
    updated_at    timestamptz not null default now(),
    primary key (provider, artist_id)
);

-- Free-form labels on items, e.g. `lang:ja` from a show's languages, or later from Atma.
create table if not exists raga.item_tags (
    provider   text        not null,
    item_type  text        not null,
    item_id    text        not null,
    tag        text        not null,
    source     text        not null,
    created_at timestamptz not null default now(),
    primary key (provider, item_type, item_id, tag)
);

-- Completed plays as the provider reports them (Spotify: recently played, tracks only).
create table if not exists raga.plays (
    provider     text        not null,
    item_type    text        not null,
    item_id      text        not null,
    played_at    timestamptz not null,
    duration_ms  integer,
    context_type text,
    context_uri  text,
    source       text        not null,
    ingested_at  timestamptz not null default now(),
    primary key (provider, item_type, item_id, played_at)
);
create index if not exists raga_plays_played_at on raga.plays (provider, played_at desc);

-- Point-in-time samples of the player. They also see episodes, audiobooks, skips and pauses,
-- which recently played does not.
create table if not exists raga.playback_samples (
    provider      text        not null,
    sampled_at    timestamptz not null,
    is_playing    boolean,
    item_type     text,
    item_id       text,
    progress_ms   integer,
    duration_ms   integer,
    device_id     text,
    device_name   text,
    device_type   text,
    context_type  text,
    context_uri   text,
    shuffle_state boolean,
    repeat_state  text,
    primary key (provider, sampled_at)
);

-- Library membership. `kind` is the provider stream (saved_tracks, followed_artists, playlists...).
create table if not exists raga.library (
    provider      text        not null,
    kind          text        not null,
    item_id       text        not null,
    added_at      timestamptz,
    state         jsonb       not null default '{}'::jsonb,
    first_seen_at timestamptz not null,
    last_seen_at  timestamptz not null,
    primary key (provider, kind, item_id)
);

-- Each complete listing of a library stream. An item absent from the latest one has been removed.
create table if not exists raga.snapshots (
    provider text        not null,
    stream   text        not null,
    taken_at timestamptz not null,
    items    integer     not null,
    primary key (provider, stream, taken_at)
);

create table if not exists raga.playlists (
    provider      text        not null,
    playlist_id   text        not null,
    name          text,
    description   text,
    owner_id      text,
    public        boolean,
    collaborative boolean,
    snapshot_id   text,
    item_total    integer,
    uri           text,
    updated_at    timestamptz not null default now(),
    primary key (provider, playlist_id)
);

-- Playlist contents per snapshot, so a playlist's history survives edits.
create table if not exists raga.playlist_items (
    provider    text        not null,
    playlist_id text        not null,
    snapshot_id text        not null default '',
    position    integer     not null,
    item_type   text,
    item_id     text,
    added_at    timestamptz,
    added_by    text,
    is_local    boolean     not null default false,
    seen_at     timestamptz not null,
    primary key (provider, playlist_id, snapshot_id, position)
);

-- Top lists by day: kind is `tracks` or `artists`, time_range the provider's window.
create table if not exists raga.top_items (
    provider   text not null,
    kind       text not null,
    time_range text not null,
    taken_on   date not null,
    rank       integer not null,
    item_id    text not null,
    primary key (provider, kind, time_range, taken_on, rank)
);

create table if not exists raga.profile (
    provider     text        primary key,
    account_id   text,
    display_name text,
    country      text,
    product      text,
    updated_at   timestamptz not null default now()
);

create table if not exists raga.devices (
    provider       text        not null,
    device_key     text        not null,   -- the provider's id, or name:type when it hides the id
    device_id      text,
    name           text,
    type           text,
    is_active      boolean,
    volume_percent integer,
    last_seen_at   timestamptz not null,
    last_active_at timestamptz,
    primary key (provider, device_key)
);

-- Latest value of small, frequently replaced things (the queue).
create table if not exists raga.state (
    provider   text        not null,
    key        text        not null,
    value      jsonb       not null,
    updated_at timestamptz not null,
    primary key (provider, key)
);

-- Library items still present in the latest complete listing of their stream. Streams listed
-- incrementally (saved_episodes) have no snapshots, so every item seen counts.
create or replace view raga.current_library as
select l.*
from raga.library l
left join lateral (
    select max(s.taken_at) as taken_at
    from raga.snapshots s
    where s.provider = l.provider and s.stream = l.kind
) latest on true
where latest.taken_at is null or l.last_seen_at >= latest.taken_at;

-- A playlist's current contents are its most recently read snapshot (playlist items are re-read
-- only when the snapshot changes). Playlists that left the library are dropped; playlists Raga
-- never saw listed (the `playlists` stream off) still show.
create or replace view raga.current_playlist_items as
with latest as (
    select distinct on (provider, playlist_id) provider, playlist_id, snapshot_id
    from raga.playlist_items
    order by provider, playlist_id, seen_at desc
)
select pi.*
from raga.playlist_items pi
join latest l
  on l.provider = pi.provider and l.playlist_id = pi.playlist_id and l.snapshot_id = pi.snapshot_id
where not exists (select 1 from raga.library lib
                  where lib.provider = pi.provider and lib.kind = 'playlists' and lib.item_id = pi.playlist_id)
   or exists (select 1 from raga.current_library cl
              where cl.provider = pi.provider and cl.kind = 'playlists' and cl.item_id = pi.playlist_id);

-- Plays grouped into sessions: a new session starts after 30 minutes with nothing played.
create or replace view raga.listening_sessions as
with ordered as (
    select p.provider, p.item_id, p.played_at, p.duration_ms,
           lag(p.played_at) over (partition by p.provider order by p.played_at) as prev_at
    from raga.plays p
), marked as (
    select o.*,
           sum(case when o.prev_at is null
                     or o.played_at - o.prev_at > interval '30 minutes'
                                                  + make_interval(secs => coalesce(o.duration_ms, 0) / 1000.0)
                    then 1 else 0 end)
               over (partition by o.provider order by o.played_at) as session_no
    from ordered o
)
select provider, session_no,
       min(played_at)                as first_played_at,
       max(played_at)                as last_played_at,
       count(*)                      as plays,
       sum(coalesce(duration_ms, 0)) as listened_ms,
       count(distinct item_id)       as distinct_items
from marked
group by provider, session_no;

-- Continuous playing of one item, from player samples (sees skips, episodes and audiobooks).
-- `completed` is three-valued, because samples are a minute or so apart:
--   true  the samples saw at least 90 % of the item;
--   false the next sample came before the item could have reached 90 % (skipped or stopped);
--   null  it may have finished between samples, or there is no later sample yet.
create or replace view raga.playback_segments as
with samples as (
    select s.*, lead(s.sampled_at) over w as next_at
    from raga.playback_samples s
    window w as (partition by s.provider order by s.sampled_at)
), playing as (
    select s.*,
           lag(s.item_id)    over w as prev_item,
           lag(s.sampled_at) over w as prev_at
    from samples s
    where s.is_playing and s.item_id is not null
    window w as (partition by s.provider order by s.sampled_at)
), marked as (
    select p.*,
           sum(case when p.prev_item is distinct from p.item_id
                     or p.sampled_at - p.prev_at > interval '3 minutes'
                    then 1 else 0 end)
               over (partition by p.provider order by p.sampled_at) as segment_no
    from playing p
), segments as (
    select provider, segment_no,
           min(item_type)   as item_type,
           min(item_id)     as item_id,
           min(sampled_at)  as started_at,
           max(sampled_at)  as ended_at,
           count(*)         as samples,
           max(progress_ms) as max_progress_ms,
           max(duration_ms) as duration_ms,
           min(device_name) as device_name,
           (array_agg(progress_ms order by sampled_at desc))[1] as last_progress_ms,
           (array_agg(next_at order by sampled_at desc))[1]     as next_sample_at
    from marked
    group by provider, segment_no
)
select provider, segment_no, item_type, item_id, started_at, ended_at, samples, max_progress_ms,
       duration_ms, device_name,
       case
           when coalesce(duration_ms, 0) = 0 then null
           when max_progress_ms >= 0.9 * duration_ms then true
           when next_sample_at is not null
                and extract(epoch from next_sample_at - ended_at) * 1000
                    < 0.9 * duration_ms - coalesce(last_progress_ms, 0) then false
       end as completed
from segments;

-- Daily totals in the database session's time zone.
create or replace view raga.daily_listening as
select provider,
       played_at::date               as day,
       count(*)                      as plays,
       sum(coalesce(duration_ms, 0)) as listened_ms,
       count(distinct item_id)       as distinct_items
from raga.plays
group by provider, played_at::date;
