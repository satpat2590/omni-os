-- Every time the owner sets a task's tag or category by hand, Atma records what the classifier had
-- predicted and what the owner chose. These rows are the gold labels the classifier is evaluated
-- and distilled on. Append-only: a row is never updated.
CREATE TABLE IF NOT EXISTS public.classification_feedback (
    id bigserial PRIMARY KEY,
    task_id integer NOT NULL REFERENCES public.tasks(id) ON DELETE CASCADE,
    -- correction: the owner's choice differs from the prediction; confirmation: it matches;
    -- manual: no prediction existed (a tag chosen at capture); category: only the root changed.
    kind text NOT NULL CHECK (kind IN ('correction', 'confirmation', 'manual', 'category')),
    predicted jsonb,
    corrected_category text,
    corrected_paths jsonb NOT NULL DEFAULT '[]'::jsonb,
    source text NOT NULL DEFAULT 'owner',
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS classification_feedback_task_idx ON public.classification_feedback(task_id);
CREATE INDEX IF NOT EXISTS classification_feedback_created_idx ON public.classification_feedback(created_at);
