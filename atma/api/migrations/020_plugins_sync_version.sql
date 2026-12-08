-- Versioned plugin writes (OMNI-170): a slower, older poll must not overwrite a record
-- a newer poll already advanced, nor move a config cursor backward.
--
-- sync_version stores the public.plugin_sync_runs.id of the sync that last wrote a record;
-- cursor_version stores the public.plugin_sync_runs.id of the sync that last advanced a cursor.
-- Both default to 0 so pre-existing rows accept the next real sync (ids start at 1).

ALTER TABLE public.plugin_records
    ADD COLUMN IF NOT EXISTS sync_version BIGINT NOT NULL DEFAULT 0;

ALTER TABLE public.plugin_configs
    ADD COLUMN IF NOT EXISTS cursor_version BIGINT NOT NULL DEFAULT 0;
