ALTER TABLE public.tasks ADD COLUMN IF NOT EXISTS routine jsonb;
ALTER TABLE IF EXISTS public.task_completions ADD COLUMN IF NOT EXISTS check_in jsonb;

CREATE TABLE IF NOT EXISTS public.task_schedule_revisions (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    task_id integer NOT NULL REFERENCES public.tasks(id) ON DELETE CASCADE,
    changed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    routine jsonb
);

CREATE OR REPLACE FUNCTION public.record_task_schedule() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF (TG_OP = 'INSERT' AND NEW.routine IS NOT NULL)
        OR (TG_OP = 'UPDATE' AND OLD.routine IS DISTINCT FROM NEW.routine) THEN
        INSERT INTO public.task_schedule_revisions(task_id,routine) VALUES (NEW.id, NEW.routine);
    END IF;
    RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS task_schedule_history ON public.tasks;
CREATE TRIGGER task_schedule_history AFTER INSERT OR UPDATE OF routine ON public.tasks
    FOR EACH ROW EXECUTE FUNCTION public.record_task_schedule();
