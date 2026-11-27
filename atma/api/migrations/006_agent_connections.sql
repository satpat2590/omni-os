-- A revision invalidates the private installation's projections. Updating one
-- row orders revisions by commit; a rolled-back write cannot wake a client.
CREATE TABLE IF NOT EXISTS public.atma_change_clock (
    singleton boolean PRIMARY KEY CHECK (singleton),
    revision bigint NOT NULL,
    transaction_id bigint NOT NULL
);
CREATE OR REPLACE FUNCTION public.invalidate_atma_views() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO public.atma_change_clock VALUES (true,1,txid_current())
    ON CONFLICT (singleton) DO UPDATE SET revision=atma_change_clock.revision+1,
                                         transaction_id=excluded.transaction_id
    WHERE atma_change_clock.transaction_id <> excluded.transaction_id;
    IF FOUND THEN
        PERFORM pg_notify('atma_view_changed','');
    END IF;
    RETURN NULL;
END $$;

DO $$
DECLARE rel text;
BEGIN
    FOREACH rel IN ARRAY ARRAY['tasks','task_completions','tags','task_tags'] LOOP
        IF to_regclass('public.' || rel) IS NOT NULL THEN
            EXECUTE format('DROP TRIGGER IF EXISTS invalidate_atma ON public.%I', rel);
            EXECUTE format('CREATE TRIGGER invalidate_atma AFTER INSERT OR UPDATE OR DELETE ON public.%I
                            FOR EACH ROW EXECUTE FUNCTION public.invalidate_atma_views()', rel);
        END IF;
    END LOOP;
END $$;

CREATE TABLE IF NOT EXISTS public.atma_connections (
    id uuid PRIMARY KEY,
    name text NOT NULL,
    token_digest text NOT NULL UNIQUE,
    permissions text[] NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    revoked_at timestamptz
);
CREATE TABLE IF NOT EXISTS public.atma_request_receipts (
    connection_id uuid NOT NULL REFERENCES public.atma_connections,
    request_id text NOT NULL,
    fingerprint text NOT NULL,
    result jsonb NOT NULL,
    PRIMARY KEY(connection_id,request_id)
);
