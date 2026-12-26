-- Verified-device browser access: passkey-only invites, enrolled WebAuthn public keys,
-- and short-lived same-origin session digests. REST and MCP bearer connections are unchanged.
ALTER TABLE public.atma_connection_invites
    ADD COLUMN IF NOT EXISTS passkey_only boolean NOT NULL DEFAULT false;

CREATE TABLE IF NOT EXISTS public.atma_passkeys (
    credential_id bytea PRIMARY KEY,
    connection_id uuid NOT NULL UNIQUE REFERENCES public.atma_connections(id) ON DELETE CASCADE,
    public_key bytea NOT NULL,
    sign_count bigint NOT NULL CHECK (sign_count >= 0),
    user_handle bytea NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS public.atma_browser_sessions (
    token_digest text PRIMARY KEY,
    connection_id uuid NOT NULL REFERENCES public.atma_passkeys(connection_id) ON DELETE CASCADE,
    expires_at timestamptz NOT NULL
);

CREATE INDEX IF NOT EXISTS atma_browser_sessions_expiry
    ON public.atma_browser_sessions (expires_at);
