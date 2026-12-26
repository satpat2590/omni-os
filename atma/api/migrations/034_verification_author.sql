-- A guide is optional. Only attribute a verification when its author is known.
ALTER TABLE IF EXISTS public.verifications ALTER COLUMN created_by DROP DEFAULT;
