-- classification_feedback becomes the task's classification history, not only the owner's labels.
-- actor: who changed it (cli, connection:<id>, ...). previous_paths: the tags linked before the change,
-- in the shape of corrected_paths. Two kinds that are history only, never training labels:
-- resuggest (Atma classified the task again) and cleared (the owner removed its Soul Tree node).
ALTER TABLE public.classification_feedback ADD COLUMN IF NOT EXISTS actor text;
ALTER TABLE public.classification_feedback
    ADD COLUMN IF NOT EXISTS previous_paths jsonb NOT NULL DEFAULT '[]'::jsonb;
ALTER TABLE public.classification_feedback DROP CONSTRAINT IF EXISTS classification_feedback_kind_check;
ALTER TABLE public.classification_feedback ADD CONSTRAINT classification_feedback_kind_check
    CHECK (kind IN ('correction', 'confirmation', 'manual', 'category', 'resuggest', 'cleared'));
