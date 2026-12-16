-- Explicit host shares and remote clients are independent of provider telemetry.
create table if not exists raga.invitations (
    digest text primary key, scopes text[] not null, expires timestamptz not null
);
create table if not exists raga.clients (
    id uuid primary key, name text not null, digest text unique not null,
    scopes text[] not null, created timestamptz not null default now(), revoked timestamptz
);
create table if not exists raga.roots (
    id uuid primary key, path text unique not null, online boolean not null default false
);
create table if not exists raga.audio (
    id uuid primary key, path text unique not null, size bigint not null, modified bigint not null
);
create table if not exists raga.memberships (
    root uuid references raga.roots on delete cascade,
    track uuid references raga.audio on delete cascade, primary key(root,track)
);
create table if not exists raga.projects (
    id uuid primary key, revision integer not null
);
create table if not exists raga.revisions (
    project uuid references raga.projects, revision integer not null,
    saved timestamptz not null default now(), data jsonb not null, primary key(project,revision)
);
create table if not exists raga.assets (
    digest text primary key, audio bytea not null
);
create table if not exists raga.host_changes (
    kind text primary key, version bigint not null default 0
);
insert into raga.host_changes(kind) values ('library'),('projects') on conflict do nothing;
