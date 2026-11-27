-- Card dependency DAG for the Omni development board.
-- Append-only, idempotent, qualified names (safe with an empty search_path).

create table if not exists board.card_dependencies (
    card_id       bigint      not null references board.cards (id) on delete cascade,
    depends_on_id bigint      not null references board.cards (id) on delete cascade,
    created_at    timestamptz not null default now(),
    primary key (card_id, depends_on_id),
    check (card_id <> depends_on_id)
);

create index if not exists card_dependencies_depends_on
    on board.card_dependencies (depends_on_id, card_id);

do $$
declare
    con record;
begin
    for con in
        select c.conname
        from pg_catalog.pg_constraint c
        join pg_catalog.pg_class t on t.oid = c.conrelid
        join pg_catalog.pg_namespace n on n.oid = t.relnamespace
        where n.nspname = 'board'
          and t.relname = 'events'
          and c.contype = 'c'
          and pg_catalog.pg_get_constraintdef(c.oid) like '%kind%'
    loop
        execute pg_catalog.format('alter table board.events drop constraint if exists %I', con.conname);
    end loop;

    alter table board.events
        add constraint events_kind_check
        check (kind in (
            'created',
            'edited',
            'claimed',
            'released',
            'moved',
            'commented',
            'linked',
            'dep_added',
            'dep_removed',
            'delegated'
        ));
end $$;
