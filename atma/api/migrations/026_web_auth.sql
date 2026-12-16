-- Web sign-in accounts (owner and read-only viewer) for remote Atma UI sessions.
-- Authenticated logins issue time-bounded bearer credentials in public.atma_connections
-- (named web:<username>:<device>) so existing bearer auth, permissions, last_used_at,
-- expires_at, revocation, and request receipts apply uniformly.
CREATE TABLE IF NOT EXISTS public.atma_web_users (
    id bigserial PRIMARY KEY,
    username text NOT NULL UNIQUE CHECK (
        char_length(username) BETWEEN 2 AND 120
        AND username = lower(btrim(username))
    ),
    display_name text NOT NULL DEFAULT '',
    password_hash text NOT NULL,
    role text NOT NULL DEFAULT 'owner' CHECK (role IN ('owner', 'viewer')),
    permissions text[] NOT NULL,
    is_active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    last_login_at timestamptz
);

CREATE INDEX IF NOT EXISTS idx_atma_web_users_active
    ON public.atma_web_users (is_active)
    WHERE is_active = true;

CREATE INDEX IF NOT EXISTS idx_atma_connections_active_name
    ON public.atma_connections (name)
    WHERE revoked_at IS NULL;
