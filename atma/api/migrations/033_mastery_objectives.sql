-- Per-objective mastery projections (OMNI-176 review). Several curriculum objectives can
-- share one Soul Tree node; replaying one objective must not wipe another's stored progress.
CREATE TABLE IF NOT EXISTS public.mastery_objective_projections (
    owner_id                INTEGER     NOT NULL REFERENCES public.users(id),
    objective_id            TEXT        NOT NULL,
    node_id                 TEXT        NOT NULL,
    demonstrated_score      NUMERIC(5,2) NOT NULL DEFAULT 0 CHECK (demonstrated_score >= 0 AND demonstrated_score <= 100),
    learned_score           NUMERIC(5,2) NOT NULL DEFAULT 0 CHECK (learned_score >= 0 AND learned_score <= 100),
    current_score           NUMERIC(5,2) NOT NULL DEFAULT 0 CHECK (current_score >= 0 AND current_score <= 100),
    coverage                NUMERIC(5,4) NOT NULL DEFAULT 0 CHECK (coverage >= 0 AND coverage <= 1),
    rank                    TEXT        NOT NULL DEFAULT 'unassessed',
    freshness               TEXT        NOT NULL DEFAULT 'unassessed',
    last_assessed_at        TIMESTAMPTZ,
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (owner_id, objective_id)
);
CREATE INDEX IF NOT EXISTS idx_mastery_objective_projections_node
    ON public.mastery_objective_projections (owner_id, node_id);
