-- Multi-harness card delegation: target harness, review tier, and delegated event kind.
-- Append-only and idempotent; preserves dependency event kinds ('dep_added', 'dep_removed').

ALTER TABLE board.cards
    ADD COLUMN IF NOT EXISTS target_harness text
    CHECK (target_harness IS NULL OR target_harness IN (
        'claude-code', 'codex', 'antigravity', 'opencode', 'pi', 'dsh', 'human'
    ));

ALTER TABLE board.cards
    ADD COLUMN IF NOT EXISTS review_tier text NOT NULL DEFAULT 'auto'
    CHECK (review_tier IN ('auto', 'human'));

DO $$
DECLARE
    con_name text;
BEGIN
    FOR con_name IN
        SELECT c.conname
        FROM pg_catalog.pg_constraint c
        JOIN pg_catalog.pg_attribute a
          ON a.attrelid = c.conrelid
         AND a.attnum = ANY (c.conkey)
        WHERE c.conrelid = 'board.events'::pg_catalog.regclass
          AND c.contype = 'c'
          AND a.attname = 'kind'
    LOOP
        EXECUTE pg_catalog.format(
            'ALTER TABLE board.events DROP CONSTRAINT %I',
            con_name
        );
    END LOOP;

    ALTER TABLE board.events
        ADD CONSTRAINT events_kind_check
        CHECK (kind IN (
            'created', 'edited', 'claimed', 'released', 'moved',
            'commented', 'linked', 'dep_added', 'dep_removed', 'delegated'
        ));
END
$$;
