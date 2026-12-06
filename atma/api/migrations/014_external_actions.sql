-- External-action log: records off-Atma actions performed by external agents (e.g. calendar
-- writes, emails, notes, reminders) so the owner can review capability gaps and decide which
-- workflows to build or embed into Atma.
--
-- Connections are revoked rather than deleted, and ON DELETE SET NULL keeps the log intact if a
-- connection or linked task is ever removed.
CREATE TABLE IF NOT EXISTS public.atma_external_actions (
    id bigserial PRIMARY KEY,
    owner_id integer NOT NULL DEFAULT 1 REFERENCES public.users(id),
    connection_id uuid REFERENCES public.atma_connections(id) ON DELETE SET NULL,
    connection_name text NOT NULL CHECK (length(btrim(connection_name)) > 0),
    occurred_at timestamptz NOT NULL DEFAULT now(),
    service text NOT NULL CHECK (length(btrim(service)) > 0),
    action text NOT NULL CHECK (length(btrim(action)) > 0),
    summary text NOT NULL CHECK (length(btrim(summary)) > 0),
    task_id integer REFERENCES public.tasks(id) ON DELETE SET NULL,
    external_ref text,
    gap_category text,
    payload jsonb NOT NULL DEFAULT '{}'::jsonb,
    review_status text NOT NULL DEFAULT 'open'
        CHECK (review_status IN ('open', 'reviewed', 'planned', 'embedded', 'dismissed')),
    review_note text,
    reviewed_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS atma_external_actions_owner_status_occurred_idx
    ON public.atma_external_actions (owner_id, review_status, occurred_at DESC);

CREATE INDEX IF NOT EXISTS atma_external_actions_owner_service_idx
    ON public.atma_external_actions (owner_id, service);
