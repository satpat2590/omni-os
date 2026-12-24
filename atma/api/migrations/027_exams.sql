-- Level exams (OMNI-320). One session is one sitting of an exam pack (atma/exams/*.yaml).
-- Each question is stored as it was asked, with its accepted answers, so a later pack revision never
-- changes what an old result meant. A finished session's evidence goes to public.plugin_records.
CREATE TABLE IF NOT EXISTS public.exam_sessions (
    id          UUID        PRIMARY KEY,
    owner_id    INTEGER     NOT NULL REFERENCES public.users(id),
    exam        TEXT        NOT NULL,
    revision    INTEGER     NOT NULL,
    kind        TEXT        NOT NULL CHECK (kind IN ('placement', 'level', 'check')),
    level       TEXT        NOT NULL,          -- the level being asked now; a placement test moves it up
    skill       TEXT,                          -- check only
    audio       BOOLEAN     NOT NULL DEFAULT TRUE,
    status      TEXT        NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'finished', 'stopped')),
    started_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finished_at TIMESTAMPTZ,
    result      JSONB,
    CHECK ((kind = 'check') = (skill IS NOT NULL)),
    CHECK ((status = 'open') = (finished_at IS NULL))
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_exam_sessions_one_open
    ON public.exam_sessions (owner_id, exam) WHERE status = 'open';
CREATE INDEX IF NOT EXISTS idx_exam_sessions_owner_finished
    ON public.exam_sessions (owner_id, exam, finished_at DESC);

CREATE TABLE IF NOT EXISTS public.exam_answers (
    session_id  UUID        NOT NULL REFERENCES public.exam_sessions(id) ON DELETE CASCADE,
    position    INTEGER     NOT NULL CHECK (position > 0),
    level       TEXT        NOT NULL,
    skill       TEXT        NOT NULL,
    item_id     TEXT        NOT NULL,
    question    JSONB       NOT NULL,          -- what the learner sees; never holds the answer
    accepted    JSONB       NOT NULL,          -- the answer key; sent only once it can't help
    response    TEXT,                          -- NULL with answered_at set means "I don't know"
    correct     BOOLEAN,
    answered_at TIMESTAMPTZ,
    PRIMARY KEY (session_id, position),
    CHECK ((answered_at IS NULL) = (correct IS NULL))
);
