-- Pairing invites: a one-time code the owner hands a new client, which the client redeems for its
-- own connection credential (atma_connections, 006) without the owner copying a credential file.
--
-- Only the code's SHA-256 digest is stored. A code is single-use and short-lived: redeeming it sets
-- redeemed_at and the connection it created; an expired or redeemed code is refused. Invites are
-- kept as the audit trail of how each connection was made.
CREATE TABLE IF NOT EXISTS public.atma_connection_invites (
    id uuid PRIMARY KEY,
    name text NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 100),
    permissions text[] NOT NULL,
    code_digest text NOT NULL UNIQUE,
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    redeemed_at timestamptz,
    connection_id uuid REFERENCES public.atma_connections(id),
    CHECK (expires_at > created_at),
    CHECK ((redeemed_at IS NULL) = (connection_id IS NULL))
);
