-- Versioned plugin writes (OMNI-170): a slower, older poll must not overwrite a record
-- a newer poll already advanced, nor move a config cursor backward.
--
-- sync_version stores the plugins.sync_runs.id of the sync that last wrote a record;
-- cursor_version stores the plugins.sync_runs.id of the sync that last advanced a cursor.
-- Both default to 0 so pre-existing rows accept the next real sync (ids start at 1).

alter table plugins.records
    add column if not exists sync_version bigint not null default 0;

alter table plugins.configs
    add column if not exists cursor_version bigint not null default 0;
