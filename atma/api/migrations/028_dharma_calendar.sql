-- A floating civil date must never shift when a client changes time zones.
ALTER TABLE public.tasks ADD COLUMN IF NOT EXISTS scheduled_on date;
