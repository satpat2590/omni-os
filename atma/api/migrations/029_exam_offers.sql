-- A learning guide's side of exams (OMNI-350): exams it wrote for one owner, and its offers to sit one.
-- Revisions are kept, because an open session is graded against the revision it started with.
CREATE TABLE IF NOT EXISTS public.exam_packs (
    owner_id   INTEGER     NOT NULL REFERENCES public.users(id),
    exam       TEXT        NOT NULL CHECK (exam LIKE 'guide-%'),
    revision   INTEGER     NOT NULL CHECK (revision > 0),
    author     TEXT        NOT NULL,          -- the connection's name when it was written
    document   JSONB       NOT NULL,          -- holds the answer key; no API returns it
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (owner_id, exam, revision)
);

CREATE TABLE IF NOT EXISTS public.exam_offers (
    id          UUID        PRIMARY KEY,
    owner_id    INTEGER     NOT NULL REFERENCES public.users(id),
    author      TEXT        NOT NULL,
    exam        TEXT        NOT NULL,
    revision    INTEGER     NOT NULL,          -- what the owner said yes to, even if the exam is rewritten
    kind        TEXT        NOT NULL CHECK (kind IN ('placement', 'level', 'check')),
    level       TEXT,
    skill       TEXT,
    reason      TEXT        NOT NULL DEFAULT '',
    task_id     INTEGER     REFERENCES public.tasks(id) ON DELETE SET NULL,
    status      TEXT        NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'accepted', 'declined', 'replaced')),
    session_id  UUID        REFERENCES public.exam_sessions(id) ON DELETE SET NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    answered_at TIMESTAMPTZ
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_exam_offers_one_open ON public.exam_offers (owner_id) WHERE status = 'open';
CREATE INDEX IF NOT EXISTS idx_exam_offers_owner ON public.exam_offers (owner_id, created_at DESC);
