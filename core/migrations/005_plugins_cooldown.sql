-- Provider cooldown (OMNI-233): when a provider answers HTTP 429 with a Retry-After, core records
-- when polling may resume. While blocked_until is in the future, sync and health skip the provider
-- instead of retrying every schedule tick (which wastes quota and fills sync_runs with failures).
-- A successful sync clears both columns.

alter table plugins.configs
    add column if not exists blocked_until  timestamptz,
    add column if not exists blocked_reason text;
