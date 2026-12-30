import { Check, Volume2, X } from "lucide-react";
import { type FormEvent, useCallback, useEffect, useRef, useState } from "react";
import {
  ApiError,
  api,
  type Connection,
  can,
  type Exam,
  type ExamQuestion,
  type ExamSession,
  type ExamStart,
  Offline,
} from "../api/client";
import { findVoice, speak } from "../speech";

const muted = { color: "var(--ink-muted)" };
const secondary = { color: "var(--ink-secondary)" };
const hairline = { borderColor: "var(--border-subtle)" };
const good = { color: "var(--accent-emerald)" };
const bad = { color: "var(--accent-rose)" };

const explain = (error: unknown) =>
  error instanceof Offline
    ? "Exams need the bridge: it asks and grades the questions."
    : (error as Error).message;

const percent = (score: { correct?: number; total?: number }) =>
  score.total ? Math.round((100 * (score.correct ?? 0)) / score.total) : 0;

const day = (at?: string | null) => (at ? new Date(at).toLocaleDateString() : "");

function nameOf(list: Array<{ id: string; name: string }>, id: string | null | undefined): string {
  return list.find((entry) => entry.id === id)?.name ?? id ?? "";
}

function sessionTitle(exam: Exam, s: { kind: string; level: string; skill?: string | null }): string {
  if (s.kind === "placement") return "Placement test";
  if (s.kind === "level") return `${nameOf(exam.levels, s.level)} exam`;
  return `${nameOf(exam.skills, s.skill)} check, ${nameOf(exam.levels, s.level)}`;
}

/** Level exams: find your level in a subject, sit one level, or check one skill. */
export function Exams({
  requested,
  conn,
  onFinished,
  onSitting,
}: {
  requested?: { exam: string | null; level: string | null } | null;
  conn: Connection;
  onFinished: () => void;
  onSitting?: (sitting: boolean) => void;
}) {
  const [exams, setExams] = useState<Exam[] | null>(null);
  const [session, setSession] = useState<ExamSession | null>(null);
  const sitting = session !== null;
  useEffect(() => {
    onSitting?.(sitting);
    return () => onSitting?.(false);
  }, [sitting, onSitting]);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      setExams(await api.listExams(conn));
      setError(null);
    } catch (err) {
      setError(
        err instanceof ApiError && err.status === 404 ? "This bridge is too old for exams." : explain(err),
      );
    }
  }, [conn]);

  useEffect(() => {
    void load();
  }, [load]);

  const run = async (call: () => Promise<ExamSession>) => {
    setBusy(true);
    setError(null);
    try {
      const next = await call();
      setSession(next);
      if (next.status !== "open") {
        void load();
        onFinished();
      }
    } catch (err) {
      setError(explain(err));
    } finally {
      setBusy(false);
    }
  };

  const exam = session ? exams?.find((e) => e.id === session.exam) : undefined;

  return (
    <div className="mx-auto w-full max-w-3xl px-4 py-6">
      {error && (
        <p role="alert" className="mb-4 text-sm" style={bad}>
          {error}
        </p>
      )}
      {session && exam ? (
        session.status === "open" ? (
          <Sitting
            key={session.id}
            exam={exam}
            session={session}
            busy={busy}
            onAnswer={(position, response) =>
              run(() => api.answerExam(conn, session.id, { position, response }))
            }
            onStop={() => run(() => api.stopExam(conn, session.id))}
            onLeave={() => {
              setSession(null);
              void load();
            }}
          />
        ) : (
          <Result exam={exam} session={session} onClose={() => setSession(null)} />
        )
      ) : (
        <>
          <h1 className="text-2xl font-semibold">Exams</h1>
          <p className="mt-1 text-sm" style={secondary}>
            Find out what you can really do. The bridge grades every answer, and passing an exam or check
            verifies that day's check-ins for the skills you passed.
          </p>
          {!exams && !error && (
            <p className="mt-6 text-sm" style={muted}>
              Loading…
            </p>
          )}
          {exams
            ?.slice()
            .sort((a, b) => Number(b.id === requested?.exam) - Number(a.id === requested?.exam))
            .map((e) => (
              <Overview
                key={e.id}
                requestedLevel={e.id === requested?.exam ? requested.level : null}
                exam={e}
                busy={busy}
                canSit={can(conn, "confirm")}
                onStart={(body) =>
                  run(async () =>
                    api.startExam(conn, {
                      exam: e.id,
                      audio: !e.speech || (await findVoice(e.speech)) !== null,
                      ...body,
                    }),
                  )
                }
                onOpen={(id) => run(() => api.getExam(conn, id))}
              />
            ))}
        </>
      )}
    </div>
  );
}

function Overview({
  requestedLevel,
  exam,
  busy,
  canSit,
  onStart,
  onOpen,
}: {
  requestedLevel: string | null;
  exam: Exam;
  busy: boolean;
  canSit: boolean;
  onStart: (body: Omit<ExamStart, "exam" | "audio">) => void;
  onOpen: (sessionId: string) => void;
}) {
  const firstName = exam.levels[0]?.name ?? "";
  const onlyLevel = exam.levels.length === 1 ? exam.levels[0] : undefined;
  // Practise the level above the one already passed.
  const upNext = exam.levels[exam.levels.findIndex((l) => l.id === exam.level) + 1] ?? exam.levels.at(-1);
  const [level, setLevel] = useState(exam.levels.find((l) => l.id === requestedLevel)?.id ?? upNext?.id);
  const checkLevel = exam.levels.find((l) => l.id === level);
  const blocked = busy || !canSit || Boolean(exam.open_session);
  const untested = exam.skills
    .filter((s) => !s.tested)
    .map((s) => s.name.toLowerCase())
    .join(", ");
  const headline = exam.level
    ? `Your level: ${nameOf(exam.levels, exam.level)}`
    : exam.tested
      ? `${firstName}: not passed yet`
      : "Not tested yet";

  return (
    <section aria-label={exam.name} className="mt-6">
      <div className="sanctuary-card p-5">
        <div className="studio-cap">{exam.name}</div>
        <div className="mt-1 flex flex-wrap items-center justify-between gap-3">
          <h2 className="text-xl font-semibold">{headline}</h2>
          {exam.open_session ? (
            <button
              type="button"
              className="sanctuary-btn-primary"
              disabled={busy || !canSit}
              onClick={() => exam.open_session && onOpen(exam.open_session)}
            >
              Continue your exam
            </button>
          ) : (
            <button
              type="button"
              className="sanctuary-btn-primary"
              disabled={blocked}
              onClick={() =>
                onStart(onlyLevel ? { kind: "level", level: onlyLevel.id } : { kind: "placement" })
              }
            >
              {onlyLevel ? "Take the exam" : "Find my level"}
            </button>
          )}
        </div>
        <p className="mt-2 text-sm" style={secondary}>
          {onlyLevel ? "" : `The placement test starts at ${firstName} and moves up while you pass. `}
          Passing takes {exam.pass_overall}% overall and {exam.pass_skill}% in every skill.
        </p>
        {!canSit && (
          <p className="mt-2 text-sm" style={secondary}>
            This device can see results but can't sit exams. Pair it with the confirm permission to take one.
          </p>
        )}
      </div>

      <h3 className="studio-cap mt-6">Levels</h3>
      <ol className="mt-2 divide-y border-y" style={hairline}>
        {exam.levels.map((l) => (
          <li key={l.id} className="py-3" style={hairline}>
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div className="min-w-0 flex-1">
                <div className="font-medium">
                  {l.name}
                  {l.id === requestedLevel && <span className="studio-cap ml-2">From Bhasa</span>}
                </div>
                <p className="text-sm" style={secondary}>
                  {l.description}
                </p>
              </div>
              <div className="flex items-center gap-3">
                <span className="text-sm" style={l.latest ? (l.latest.passed ? good : bad) : muted}>
                  {l.latest
                    ? `${l.latest.passed ? "Passed" : "Not passed"}, ${percent(l.latest)}%`
                    : "Not tested"}
                </span>
                <button
                  type="button"
                  className="sanctuary-btn-ghost"
                  disabled={blocked}
                  aria-label={`Take the ${l.name} exam`}
                  onClick={() => onStart({ kind: "level", level: l.id })}
                >
                  Take exam
                </button>
              </div>
            </div>
            {l.latest && (
              <p className="mt-1 text-xs" style={muted}>
                {day(l.latest.at)}: {scores(exam, l.latest)}
              </p>
            )}
          </li>
        ))}
      </ol>

      <h3 className="studio-cap mt-6">Check one skill</h3>
      <p className="mt-1 text-sm" style={secondary}>
        Ten questions, with the answer after each. Good for daily practice; it doesn't change your level.
      </p>
      <label className="mt-3 flex items-center gap-2 text-sm">
        Level
        <select
          className="sanctuary-input"
          style={{ width: "auto" }}
          value={level}
          onChange={(e) => setLevel(e.target.value)}
        >
          {exam.levels.map((l) => (
            <option key={l.id} value={l.id}>
              {l.name}
            </option>
          ))}
        </select>
      </label>
      <div className="mt-3 flex flex-wrap gap-2">
        {checkLevel?.skills.map((skill) => (
          <button
            key={skill}
            type="button"
            className="sanctuary-btn-ghost"
            disabled={blocked}
            onClick={() => onStart({ kind: "check", level: checkLevel.id, skill })}
          >
            {nameOf(exam.skills, skill)}
          </button>
        ))}
      </div>

      <p className="mt-6 text-xs" style={muted}>
        {exam.author && `Written by ${exam.author}; nobody has reviewed these questions. `}
        {untested && `Not tested here: ${untested}. `}
        {exam.note}
      </p>

      {exam.history.length > 0 && (
        <>
          <h3 className="studio-cap mt-6">Past results</h3>
          <ul className="mt-2 divide-y border-y text-sm" style={hairline}>
            {exam.history.map((h) => (
              <li key={h.id} style={hairline}>
                <button
                  type="button"
                  className="flex w-full items-center justify-between gap-3 py-2 text-left"
                  disabled={busy || !canSit}
                  onClick={() => onOpen(h.id)}
                >
                  <span>{sessionTitle(exam, h)}</span>
                  <span style={muted}>
                    {h.status === "stopped" ? "Stopped early, " : ""}
                    {day(h.finished_at)}
                  </span>
                </button>
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}

function scores(
  exam: Exam,
  result: { skills?: Record<string, { correct: number; total: number }>; not_tested?: string[] },
): string {
  const parts = exam.skills.flatMap(({ id, name }) => {
    const s = result.skills?.[id];
    return s ? [`${name} ${s.correct}/${s.total}`] : [];
  });
  for (const skill of result.not_tested ?? []) parts.push(`${nameOf(exam.skills, skill)} not tested`);
  return parts.join(", ");
}

export function Sitting({
  exam,
  session,
  busy,
  onAnswer,
  onStop,
  onLeave,
}: {
  exam: Exam;
  session: ExamSession;
  busy: boolean;
  onAnswer: (position: number, response: string | null) => void;
  onStop: () => void;
  onLeave: () => void;
}) {
  const firstOpen = session.questions.find((q) => !q.answered)?.position ?? 1;
  // A skill check stays on the answered question until the learner moves on; an exam moves straight on.
  const [held, setHeld] = useState<number | null>(null);
  const position = held ?? firstOpen;
  const question = session.questions.find((q) => q.position === position) ?? session.questions[0];
  if (!question) return null;
  const inLevel = session.questions.filter((q) => q.level === question.level);
  const number = inLevel.indexOf(question) + 1;

  return (
    <section aria-label={sessionTitle(exam, session)}>
      <div className="flex items-center justify-between gap-3">
        <div>
          <div className="studio-cap">
            {exam.name}: {sessionTitle(exam, session)}
          </div>
          <div className="mt-1 text-sm" style={secondary}>
            {nameOf(exam.levels, question.level)}, question {number} of {inLevel.length}
          </div>
        </div>
        <div className="flex gap-2">
          <button type="button" className="sanctuary-btn-ghost" onClick={onLeave}>
            Continue later
          </button>
          <button type="button" className="sanctuary-btn-ghost" disabled={busy} onClick={onStop}>
            Stop
          </button>
        </div>
      </div>
      <div
        role="progressbar"
        aria-label="Questions answered in this level"
        aria-valuenow={number - 1}
        aria-valuemin={0}
        aria-valuemax={inLevel.length}
        className="mt-3 h-1 w-full"
        style={{ background: "var(--border-subtle)" }}
      >
        <div
          className="h-full"
          style={{ background: "var(--lime)", width: `${(100 * (number - 1)) / inLevel.length}%` }}
        />
      </div>
      <Question
        key={question.position}
        exam={exam}
        question={question}
        busy={busy}
        onAnswer={(response) => {
          if (session.kind === "check") setHeld(question.position);
          onAnswer(question.position, response);
        }}
        onNext={() => setHeld(null)}
      />
    </section>
  );
}

function Question({
  exam,
  question,
  busy,
  onAnswer,
  onNext,
}: {
  exam: Exam;
  question: ExamQuestion;
  busy: boolean;
  onAnswer: (response: string | null) => void;
  onNext: () => void;
}) {
  const [typed, setTyped] = useState("");
  const input = useRef<HTMLInputElement>(null);
  const next = useRef<HTMLButtonElement>(null);
  const language = (target?: boolean) => (target ? exam.language : undefined);
  const { say, answered } = question;

  useEffect(() => {
    if (answered) next.current?.focus();
    else input.current?.focus();
  }, [answered]);

  useEffect(() => {
    if (say) void speak(say, exam.speech);
    return () => window.speechSynthesis?.cancel();
  }, [say, exam.speech]);

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (typed.trim()) onAnswer(typed);
  };

  return (
    <div className="sanctuary-card mt-4 p-5">
      <p className="text-sm" style={secondary}>
        {question.instruction}
      </p>
      {question.passage && (
        <p lang={exam.language} className="mt-3 whitespace-pre-line text-lg leading-relaxed">
          {question.passage}
        </p>
      )}
      {say && (
        <button
          type="button"
          className="sanctuary-btn-ghost mt-3"
          onClick={() => void speak(say, exam.speech)}
        >
          <Volume2 className="h-4 w-4" aria-hidden="true" /> Play again
        </button>
      )}
      <h2
        lang={language(question.prompt_target)}
        className={`mt-3 font-semibold ${question.prompt_target ? "text-3xl" : "text-lg"}`}
        style={{ letterSpacing: "normal" }}
      >
        {question.prompt}
      </h2>
      {question.hint && (
        <p className="mt-1 text-sm" style={muted}>
          {question.hint}
        </p>
      )}

      {question.type === "typed" && !answered && (
        <form className="mt-4 flex gap-2" onSubmit={submit}>
          <input
            ref={input}
            className="sanctuary-input"
            aria-label="Your answer"
            autoCapitalize="none"
            autoComplete="off"
            autoCorrect="off"
            spellCheck={false}
            value={typed}
            onChange={(e) => setTyped(e.target.value)}
          />
          <button type="submit" className="sanctuary-btn-primary" disabled={busy || !typed.trim()}>
            Answer
          </button>
        </form>
      )}

      {question.type === "choice" && (
        <div className="mt-4 grid gap-2 sm:grid-cols-2">
          {question.choices?.map((choice) => {
            const right = answered && choice === question.answer;
            const wrong = answered && choice === question.response && !question.correct;
            return (
              <button
                key={choice}
                type="button"
                lang={language(question.choices_target)}
                className="sanctuary-btn-ghost"
                style={{
                  justifyContent: "flex-start",
                  textAlign: "left",
                  fontSize: question.choices_target ? "1.1rem" : undefined,
                  ...(right ? { ...good, opacity: 1 } : {}),
                  ...(wrong ? { ...bad, opacity: 1 } : {}),
                }}
                disabled={busy || answered}
                onClick={() => onAnswer(choice)}
              >
                {choice}
              </button>
            );
          })}
        </div>
      )}

      {answered && question.why && (
        <p className="mt-4 text-sm" style={secondary}>
          {question.why}
        </p>
      )}
      {answered ? (
        <div className="mt-4 flex items-center justify-between gap-3">
          <Verdict exam={exam} question={question} />
          <button ref={next} type="button" className="sanctuary-btn-primary" onClick={onNext}>
            Next
          </button>
        </div>
      ) : (
        <button
          type="button"
          className="mt-4 text-sm underline"
          style={muted}
          disabled={busy}
          onClick={() => onAnswer(null)}
        >
          I don't know
        </button>
      )}
    </div>
  );
}

function Verdict({ exam, question }: { exam: Exam; question: ExamQuestion }) {
  const Icon = question.correct ? Check : X;
  return (
    <p role="status" className="flex items-center gap-2 text-sm" style={question.correct ? good : bad}>
      <Icon className="h-4 w-4 shrink-0" aria-hidden="true" />
      <span>
        {question.correct ? "Correct: " : "The answer is "}
        <span lang={question.choices_target ? exam.language : undefined}>{question.answer}</span>
      </span>
    </p>
  );
}

export function Result({
  exam,
  session,
  onClose,
}: {
  exam: Exam;
  session: ExamSession;
  onClose: () => void;
}) {
  const levels = session.result?.levels;
  const passed = levels?.filter((l) => l.passed).at(-1);
  const answered = session.questions.filter((q) => q.answered);
  const missed = answered.filter((q) => !q.correct);
  const checkPassed = session.status === "finished" && percent(session.result ?? {}) >= exam.pass_overall;
  const headline = !levels
    ? `${session.result?.correct ?? 0} of ${session.result?.total ?? 0} correct, ${checkPassed ? "passed" : "not passed"}`
    : levels.length === 0
      ? "Stopped before a level was finished"
      : passed
        ? `Passed ${nameOf(exam.levels, passed.level)}`
        : `${nameOf(exam.levels, levels[0]?.level)}: not passed yet`;

  return (
    <section aria-label="Result">
      <div className="studio-cap">
        {exam.name}: {sessionTitle(exam, session)}
      </div>
      <h1 className="mt-1 text-2xl font-semibold">{headline}</h1>
      {!levels && !checkPassed && !exam.author && (
        <p className="mt-1 text-sm" style={secondary}>
          {exam.pass_overall}% on a finished check verifies today's check-ins. Review the answers below, then
          take another.
        </p>
      )}
      {levels?.map((l) => (
        <div key={l.level} className="mt-4 border-t pt-3" style={hairline}>
          <div className="flex justify-between gap-3">
            <span className="font-medium">{nameOf(exam.levels, l.level)}</span>
            <span style={l.passed ? good : bad}>
              {l.passed ? "Passed" : "Not passed"}, {percent(l)}%
            </span>
          </div>
          <p className="mt-1 text-sm" style={secondary}>
            {scores(exam, l)}
          </p>
        </div>
      ))}
      {missed.length > 0 && (
        <>
          <h2 className="studio-cap mt-6">To review</h2>
          <ul className="mt-2 divide-y border-y" style={hairline}>
            {missed.map((q) => (
              <li key={q.position} className="py-3 text-sm" style={hairline}>
                {(q.passage || q.say) && (
                  <p lang={exam.language} style={secondary}>
                    {q.passage ?? q.say}
                  </p>
                )}
                <p>
                  <span lang={q.prompt_target ? exam.language : undefined}>{q.prompt}</span>{" "}
                  <span style={good} lang={q.choices_target ? exam.language : undefined}>
                    {q.answer}
                  </span>
                </p>
                <p style={muted}>
                  {q.response ? `You answered ${q.response}.` : "You didn't know."} {q.why ?? q.hint}
                </p>
              </li>
            ))}
          </ul>
        </>
      )}
      <button type="button" className="sanctuary-btn-primary mt-6" onClick={onClose}>
        Done
      </button>
    </section>
  );
}
