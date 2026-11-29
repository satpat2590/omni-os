-- Domain scoping, labels, and structured metadata for the Omni development board.
-- Append-only, idempotent, qualified names (safe with an empty search_path).

ALTER TABLE board.cards
    ADD COLUMN IF NOT EXISTS domain text NOT NULL DEFAULT 'platform'
    CHECK (domain ~ '^[a-z0-9][a-z0-9-]{0,39}$');

ALTER TABLE board.cards
    ADD COLUMN IF NOT EXISTS labels text[] NOT NULL DEFAULT '{}'::text[];

ALTER TABLE board.cards
    ADD COLUMN IF NOT EXISTS metadata jsonb NOT NULL DEFAULT '{}'::jsonb;

CREATE INDEX IF NOT EXISTS cards_labels_gin
    ON board.cards USING gin (labels);

CREATE INDEX IF NOT EXISTS cards_open_domain
    ON board.cards (domain, status, priority, id)
    WHERE status NOT IN ('done', 'dropped');
