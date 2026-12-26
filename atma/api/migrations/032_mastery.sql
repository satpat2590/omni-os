-- Durable mastery (OMNI-176). Task history stays independent of these rows: moving or
-- removing a Soul Tree node never deletes attempts, assessments or projections.
-- Scores are bounded 0..100. Assessments are append-only; projections rebuild from attempts.

CREATE TABLE IF NOT EXISTS public.mastery_attempts (
    id                  BIGSERIAL   PRIMARY KEY,
    owner_id            INTEGER     NOT NULL REFERENCES public.users(id),
    curriculum_id       TEXT        NOT NULL,
    curriculum_version  TEXT        NOT NULL,
    objective_id        TEXT        NOT NULL,
    node_id             TEXT        NOT NULL,
    item_id             TEXT        NOT NULL,
    modality            TEXT        NOT NULL,
    session_id          TEXT        NOT NULL,
    provider_id         TEXT        NOT NULL,
    external_id         TEXT        NOT NULL,
    attempt_id          TEXT        NOT NULL,
    prompt              TEXT,
    response            TEXT,
    accepted            JSONB       NOT NULL DEFAULT '[]'::jsonb,
    correct             BOOLEAN,
    hinted              BOOLEAN     NOT NULL DEFAULT FALSE,
    marking_tier        TEXT        NOT NULL DEFAULT 'pack'
                        CHECK (marking_tier IN ('pack', 'study_app', 'agent_asked', 'placement', 'participation')),
    event_at            TIMESTAMPTZ NOT NULL,
    recorded_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (owner_id, provider_id, attempt_id)
);
CREATE INDEX IF NOT EXISTS idx_mastery_attempts_replay
    ON public.mastery_attempts (owner_id, objective_id, event_at, provider_id, session_id, attempt_id);

CREATE TABLE IF NOT EXISTS public.mastery_assessments (
    id                  BIGSERIAL   PRIMARY KEY,
    owner_id            INTEGER     NOT NULL REFERENCES public.users(id),
    node_id             TEXT        NOT NULL,
    objective_id        TEXT,
    modality            TEXT        NOT NULL DEFAULT '',
    policy_version      TEXT        NOT NULL,
    demonstrated_score  NUMERIC(5,2) NOT NULL CHECK (demonstrated_score >= 0 AND demonstrated_score <= 100),
    learned_score       NUMERIC(5,2) NOT NULL CHECK (learned_score >= 0 AND learned_score <= 100),
    current_score       NUMERIC(5,2) NOT NULL CHECK (current_score >= 0 AND current_score <= 100),
    coverage            NUMERIC(5,4) NOT NULL CHECK (coverage >= 0 AND coverage <= 1),
    rank                TEXT        NOT NULL,
    freshness           TEXT        NOT NULL CHECK (freshness IN ('fresh', 'stale', 'unassessed')),
    verdict             TEXT        NOT NULL,
    reason              TEXT        NOT NULL DEFAULT '',
    source_attempt_ids  BIGINT[]    NOT NULL DEFAULT '{}',
    supersedes          BIGINT      REFERENCES public.mastery_assessments(id),
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_mastery_assessments_owner_node
    ON public.mastery_assessments (owner_id, node_id, created_at DESC, id DESC);

CREATE TABLE IF NOT EXISTS public.mastery_projections (
    owner_id                INTEGER     NOT NULL REFERENCES public.users(id),
    node_id                 TEXT        NOT NULL,
    modality                TEXT        NOT NULL DEFAULT '',
    progress_mode           TEXT        NOT NULL,
    demonstrated_score      NUMERIC(5,2) NOT NULL DEFAULT 0 CHECK (demonstrated_score >= 0 AND demonstrated_score <= 100),
    learned_score           NUMERIC(5,2) NOT NULL DEFAULT 0 CHECK (learned_score >= 0 AND learned_score <= 100),
    current_score           NUMERIC(5,2) NOT NULL DEFAULT 0 CHECK (current_score >= 0 AND current_score <= 100),
    coverage                NUMERIC(5,4) NOT NULL DEFAULT 0 CHECK (coverage >= 0 AND coverage <= 1),
    rank                    TEXT        NOT NULL DEFAULT 'unassessed',
    freshness               TEXT        NOT NULL DEFAULT 'unassessed',
    accumulating_practice   INTEGER     NOT NULL DEFAULT 0 CHECK (accumulating_practice >= 0),
    last_assessed_at        TIMESTAMPTZ,
    assessment_id           BIGINT      REFERENCES public.mastery_assessments(id),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (owner_id, node_id, modality)
);

CREATE TABLE IF NOT EXISTS public.mastery_item_state (
    owner_id        INTEGER     NOT NULL REFERENCES public.users(id),
    objective_id    TEXT        NOT NULL,
    item_id         TEXT        NOT NULL,
    modality        TEXT        NOT NULL,
    stage           SMALLINT    NOT NULL DEFAULT 0 CHECK (stage BETWEEN 0 AND 3),
    stage_at        TIMESTAMPTZ,
    due_at          TIMESTAMPTZ,
    PRIMARY KEY (owner_id, objective_id, item_id, modality)
);

-- One study-session evidence record awards participation to at most one task.
CREATE TABLE IF NOT EXISTS public.curriculum_session_claims (
    owner_id        INTEGER     NOT NULL REFERENCES public.users(id),
    provider_id     TEXT        NOT NULL,
    external_id     TEXT        NOT NULL,
    task_id         INTEGER     NOT NULL,
    completion_id   INTEGER,
    claimed_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (owner_id, provider_id, external_id)
);

CREATE TABLE IF NOT EXISTS public.mastery_quiz_sessions (
    id                  UUID        PRIMARY KEY,
    owner_id            INTEGER     NOT NULL REFERENCES public.users(id),
    objective_id        TEXT        NOT NULL,
    node_id             TEXT        NOT NULL,
    modality            TEXT        NOT NULL,
    curriculum_id       TEXT        NOT NULL,
    curriculum_version  TEXT        NOT NULL,
    status              TEXT        NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'finished', 'stopped')),
    started_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finished_at         TIMESTAMPTZ,
    result              JSONB,
    CHECK ((status = 'open') = (finished_at IS NULL))
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_mastery_quiz_one_open
    ON public.mastery_quiz_sessions (owner_id, objective_id) WHERE status = 'open';

CREATE TABLE IF NOT EXISTS public.mastery_quiz_items (
    session_id  UUID        NOT NULL REFERENCES public.mastery_quiz_sessions(id) ON DELETE CASCADE,
    position    INTEGER     NOT NULL CHECK (position > 0),
    item_id     TEXT        NOT NULL,
    prompt      TEXT        NOT NULL,
    accepted    JSONB       NOT NULL,
    response    TEXT,
    correct     BOOLEAN,
    hinted      BOOLEAN     NOT NULL DEFAULT FALSE,
    answered_at TIMESTAMPTZ,
    PRIMARY KEY (session_id, position),
    CHECK ((answered_at IS NULL) = (correct IS NULL))
);

CREATE TABLE IF NOT EXISTS public.placement_opt_outs (
    owner_id        INTEGER     NOT NULL REFERENCES public.users(id),
    subtree         TEXT        NOT NULL,
    opted_out_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (owner_id, subtree)
);

CREATE TABLE IF NOT EXISTS public.agent_quiz_sessions (
    id              UUID        PRIMARY KEY,
    owner_id        INTEGER     NOT NULL REFERENCES public.users(id),
    node_id         TEXT        NOT NULL,
    recorder        TEXT        NOT NULL,
    authorized      BOOLEAN     NOT NULL DEFAULT FALSE,
    marking_tier    TEXT        NOT NULL DEFAULT 'agent_asked' CHECK (marking_tier = 'agent_asked'),
    status          TEXT        NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'finished', 'stopped')),
    questions       JSONB       NOT NULL,
    result          JSONB,
    started_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finished_at     TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS public.agent_quiz_promotions (
    id          BIGSERIAL   PRIMARY KEY,
    owner_id    INTEGER     NOT NULL REFERENCES public.users(id),
    session_id  UUID        NOT NULL REFERENCES public.agent_quiz_sessions(id),
    node_id     TEXT        NOT NULL,
    reviewer    TEXT        NOT NULL,
    pack_id     TEXT,
    document    JSONB,
    status      TEXT        NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'promoted', 'rejected')),
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_agent_quiz_promotions_node
    ON public.agent_quiz_promotions (owner_id, node_id, status);

-- Several curriculum objectives can share one Soul Tree node; replaying one
-- objective must not wipe another's stored progress.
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
