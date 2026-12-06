-- Connection lifecycle: track last_used_at for audit visibility and optional expires_at for
-- time-bounded credentials (e.g. hosted bots and rotated tokens).
ALTER TABLE public.atma_connections
    ADD COLUMN IF NOT EXISTS last_used_at timestamptz;
ALTER TABLE public.atma_connections
    ADD COLUMN IF NOT EXISTS expires_at timestamptz;

CREATE INDEX IF NOT EXISTS idx_atma_connections_expires_at
    ON public.atma_connections (expires_at)
    WHERE expires_at IS NOT NULL AND revoked_at IS NULL;
