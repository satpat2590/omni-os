-- OAuth 2.1 clients, pending consent, and authorization codes for the MCP bridge.
-- Access tokens themselves stay in public.atma_connections, so revocation, expiry,
-- scopes, and attribution match paired and granted connections.
CREATE TABLE IF NOT EXISTS public.atma_oauth_clients (
    client_id text PRIMARY KEY CHECK (char_length(client_id) BETWEEN 8 AND 200),
    client_name text NOT NULL CHECK (char_length(btrim(client_name)) BETWEEN 1 AND 100),
    redirect_uris text[] NOT NULL CHECK (cardinality(redirect_uris) BETWEEN 1 AND 10),
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.atma_oauth_requests (
    id uuid PRIMARY KEY,
    client_id text NOT NULL REFERENCES public.atma_oauth_clients(client_id),
    redirect_uri text NOT NULL,
    state text,
    scopes text[] NOT NULL,
    code_challenge text NOT NULL,
    resource text,
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    CHECK (expires_at > created_at)
);

CREATE TABLE IF NOT EXISTS public.atma_oauth_codes (
    code_digest text PRIMARY KEY,
    client_id text NOT NULL REFERENCES public.atma_oauth_clients(client_id),
    redirect_uri text NOT NULL,
    scopes text[] NOT NULL,
    code_challenge text NOT NULL,
    resource text,
    invite_id uuid REFERENCES public.atma_connection_invites(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    used_at timestamptz,
    CHECK (expires_at > created_at)
);

CREATE INDEX IF NOT EXISTS idx_atma_oauth_requests_expires_at
    ON public.atma_oauth_requests (expires_at);
CREATE INDEX IF NOT EXISTS idx_atma_oauth_codes_expires_at
    ON public.atma_oauth_codes (expires_at)
    WHERE used_at IS NULL;
