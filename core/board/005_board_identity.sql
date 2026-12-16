-- Bind this database to the repository's one board, and give each card a version for compare-and-set.
-- Append-only, idempotent, qualified names (safe with an empty search_path).
-- The identity row itself is inserted by `omni board migrate` from config/board.yaml, not by this file,
-- so a connection string never has to live in the repository.

ALTER TABLE board.cards
    ADD COLUMN IF NOT EXISTS version bigint NOT NULL DEFAULT 1;

CREATE TABLE IF NOT EXISTS board.identity (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    repo text NOT NULL CHECK (repo ~ '^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$'),
    board_id text NOT NULL CHECK (board_id ~ '^[a-z0-9][a-z0-9-]{0,63}$')
);
