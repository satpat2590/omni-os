import { Award, CheckCircle2, Compass, X } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { isLocalConnection } from "../lib/api";
import { normalizeAnswer } from "../lib/lesson";
import {
  buildLocalCheckpointQuiz,
  type LocalCheckpointQuestion,
  recordLocalCheckpointResult,
} from "../lib/localEngine";
import type { HostConnection } from "../lib/storage";
import {
  answerExamQuestion,
  type ExamSession,
  examOutcome,
  startExamSession,
  treeMetaForPack,
} from "../lib/tree";

interface SkillTestProps {
  conn: HostConnection;
  packId: string;
  title: string;
  kind: "check" | "level";
  level: string;
  skill?: string;
  unitId?: string;
  soulTreeNode?: string | null;
  /** The exam's pass mark, for a skill check. Unknown means no pass is claimed. */
  passOverall?: number;
  onCompleted: () => void;
  onClose: () => void;
}

export function SkillTest({
  conn,
  packId,
  title,
  kind,
  level,
  skill,
  unitId,
  soulTreeNode,
  passOverall,
  onCompleted,
  onClose,
}: SkillTestProps) {
  const local = isLocalConnection(conn);

  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [examSession, setExamSession] = useState<ExamSession | null>(null);
  const [localQuestions, setLocalQuestions] = useState<LocalCheckpointQuestion[]>([]);
  const [localAnswers, setLocalAnswers] = useState<Record<number, { response: string; correct: boolean }>>(
    {},
  );
  const [localIdx, setLocalIdx] = useState(0);
  const [textInput, setTextInput] = useState("");

  const start = useCallback(async () => {
    const meta = treeMetaForPack(packId);
    setBusy(true);
    setError("");
    try {
      if (local || !meta) {
        const qs = buildLocalCheckpointQuiz(packId, { unitId, level });
        setLocalQuestions(qs);
        setLocalAnswers({});
        setLocalIdx(0);
        if (!qs.length) setError("No checkpoint questions available for this section yet.");
      } else {
        const session = await startExamSession(conn, {
          exam: meta.examId,
          kind,
          level,
          skill: kind === "check" ? skill : undefined,
          audio: false,
        });
        setExamSession(session);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not start skill test.");
    } finally {
      setBusy(false);
    }
  }, [conn, kind, level, local, packId, skill, unitId]);

  useEffect(() => {
    void start();
  }, [start]);

  async function submitServerAnswer(position: number, response: string) {
    if (!examSession || busy || !response.trim()) return;
    setBusy(true);
    setError("");
    try {
      const updated = await answerExamQuestion(conn, examSession.id, position, response.trim());
      setExamSession(updated);
      setTextInput("");
      if (updated.status !== "open") {
        onCompleted();
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not submit answer.");
    } finally {
      setBusy(false);
    }
  }

  async function submitLocalAnswer(q: LocalCheckpointQuestion, response: string) {
    const correct = normalizeAnswer(response) === normalizeAnswer(q.answer);
    const nextAnswers = { ...localAnswers, [q.position]: { response, correct } };
    setLocalAnswers(nextAnswers);
    setTextInput("");
    const total = localQuestions.length;
    if (Object.keys(nextAnswers).length === total) {
      const correctCount = Object.values(nextAnswers).filter((a) => a.correct).length;
      const score = total ? Math.round((100 * correctCount) / total) : 0;
      const passed = score >= 80;
      await recordLocalCheckpointResult(unitId ?? `${packId}:${level}`, passed, score);
      onCompleted();
    }
  }

  const activeServerQ = examSession?.questions.find((q) => !q.answered);
  // A stage exam marks nothing until it ends, so there may be no answered question to report on.
  const lastMarkedServerQ = examSession?.questions.filter((q) => q.correct !== undefined).slice(-1)[0];
  const outcome = examSession ? examOutcome(examSession, passOverall) : null;
  const localCurrent = localQuestions[localIdx];
  const localDone = localQuestions.length > 0 && Object.keys(localAnswers).length === localQuestions.length;
  const localCorrectCount = Object.values(localAnswers).filter((a) => a.correct).length;
  const localScore = localQuestions.length
    ? Math.round((100 * localCorrectCount) / localQuestions.length)
    : 0;

  return (
    <section className="bhasa-card space-y-4 p-6" aria-label={`Skill test · ${title}`}>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="space-y-1">
          <div className="flex items-center gap-2">
            <Award className="h-4 w-4" style={{ color: "var(--lime)" }} aria-hidden="true" />
            <span className="bhasa-cap">
              {local ? "Local Checkpoint" : kind === "level" ? "Atma Stage Exam" : "Atma Skill Check"}
            </span>
          </div>
          <h2 className="text-xl font-semibold">{title}</h2>
          {soulTreeNode && (
            <p className="font-mono text-xs" style={{ color: "var(--ink-muted)" }}>
              Soul Tree · {soulTreeNode}
            </p>
          )}
        </div>
        <button type="button" className="bhasa-btn-ghost px-2.5 py-1 text-xs" onClick={onClose}>
          <X className="h-3.5 w-3.5" aria-hidden="true" />
          Close
        </button>
      </div>

      {error && (
        <p role="alert" className="text-sm" style={{ color: "var(--accent-rose)" }}>
          {error}
        </p>
      )}

      {busy && !examSession && !localQuestions.length && (
        <p className="text-sm" style={{ color: "var(--ink-muted)" }}>
          Preparing skill test…
        </p>
      )}

      {/* Connected Atma Exam / Skill Check */}
      {examSession &&
        (examSession.status === "open" && activeServerQ ? (
          <div className="space-y-4">
            <div
              className="flex items-center justify-between font-mono text-xs"
              style={{ color: "var(--ink-muted)" }}
            >
              <span>
                Question {activeServerQ.position} of {examSession.questions.length}
              </span>
              <span>{examSession.questions.filter((q) => q.answered).length} answered</span>
            </div>

            {lastMarkedServerQ && (
              <div
                role="status"
                className="rounded-lg border px-3 py-2 text-xs"
                style={{
                  background: "var(--surface-2)",
                  borderColor: lastMarkedServerQ.correct ? "var(--lime)" : "var(--accent-amber)",
                }}
              >
                <span style={{ color: lastMarkedServerQ.correct ? "var(--lime)" : "var(--accent-amber)" }}>
                  {lastMarkedServerQ.correct
                    ? "✓ Previous answer correct"
                    : `Previous expected: ${lastMarkedServerQ.answer ?? "see review"}`}
                </span>
                {lastMarkedServerQ.why && (
                  <span className="ml-2" style={{ color: "var(--ink-muted)" }}>
                    · {lastMarkedServerQ.why}
                  </span>
                )}
              </div>
            )}

            <div className="space-y-2">
              {activeServerQ.instruction && (
                <p className="text-xs" style={{ color: "var(--ink-muted)" }}>
                  {activeServerQ.instruction}
                </p>
              )}
              <p className="text-xl font-medium" lang={packId}>
                {activeServerQ.prompt}
              </p>
            </div>

            {activeServerQ.choices?.length ? (
              <div className="grid gap-2 sm:grid-cols-2">
                {activeServerQ.choices.map((choice) => (
                  <button
                    key={choice}
                    type="button"
                    disabled={busy}
                    className="bhasa-btn-ghost justify-start text-left text-sm"
                    onClick={() => void submitServerAnswer(activeServerQ.position, choice)}
                  >
                    {choice}
                  </button>
                ))}
              </div>
            ) : (
              <form
                className="flex flex-wrap gap-2"
                onSubmit={(e) => {
                  e.preventDefault();
                  void submitServerAnswer(activeServerQ.position, textInput);
                }}
              >
                <input
                  className="bhasa-input flex-1"
                  value={textInput}
                  disabled={busy}
                  placeholder="Type your answer…"
                  onChange={(e) => setTextInput(e.target.value)}
                />
                <button type="submit" className="bhasa-btn-primary" disabled={busy || !textInput.trim()}>
                  Submit
                </button>
              </form>
            )}
          </div>
        ) : (
          <div
            className="space-y-3 rounded-xl border p-4"
            style={{ background: "var(--surface-2)", borderColor: "var(--border-subtle)" }}
          >
            <div className="flex items-center gap-2">
              <CheckCircle2
                className="h-5 w-5"
                style={{ color: outcome?.passed ? "var(--lime)" : "var(--accent-amber)" }}
                aria-hidden="true"
              />
              <h3 className="text-lg font-semibold">
                {outcome?.passed ? "Skill Test Passed · Soul Tree Updated" : "Skill Test Completed"}
              </h3>
            </div>
            {outcome && outcome.percent !== null && (
              <p className="font-mono text-sm">Score: {outcome.percent}%</p>
            )}
            <div className="flex flex-wrap gap-2">
              <button type="button" className="bhasa-btn-primary text-xs" onClick={onClose}>
                Back to roadmap
              </button>
              <button type="button" className="bhasa-btn-ghost text-xs" onClick={() => void start()}>
                Retake
              </button>
            </div>
          </div>
        ))}

      {/* Standalone Local Checkpoint */}
      {local &&
        localQuestions.length > 0 &&
        (localDone ? (
          <div
            className="space-y-3 rounded-xl border p-4"
            style={{ background: "var(--surface-2)", borderColor: "var(--border-subtle)" }}
          >
            <div className="flex items-center gap-2">
              <Compass
                className="h-5 w-5"
                style={{ color: localScore >= 80 ? "var(--lime)" : "var(--accent-amber)" }}
                aria-hidden="true"
              />
              <h3 className="text-lg font-semibold">
                {localScore >= 80 ? "Local Checkpoint Passed" : "Checkpoint Complete"} · {localScore}%
              </h3>
            </div>
            <p className="text-xs" style={{ color: "var(--ink-muted)" }}>
              {localCorrectCount} of {localQuestions.length} correct. Connect an Omni host later to take
              verified Atma Soul Tree exams.
            </p>
            <div className="flex flex-wrap gap-2">
              <button type="button" className="bhasa-btn-primary text-xs" onClick={onClose}>
                Back to roadmap
              </button>
              <button type="button" className="bhasa-btn-ghost text-xs" onClick={() => void start()}>
                Try again
              </button>
            </div>
          </div>
        ) : (
          localCurrent && (
            <div className="space-y-4">
              <div className="font-mono text-xs" style={{ color: "var(--ink-muted)" }}>
                Question {localIdx + 1} of {localQuestions.length}
              </div>
              <div className="space-y-1">
                <p className="text-xs" style={{ color: "var(--ink-muted)" }}>
                  {localCurrent.instruction}
                </p>
                <p className="text-2xl font-medium" lang={packId}>
                  {localCurrent.prompt}
                </p>
              </div>

              {(() => {
                const localAnswer = localAnswers[localCurrent.position];
                if (!localAnswer) {
                  return (
                    <div className="grid gap-2 sm:grid-cols-2">
                      {localCurrent.choices.map((choice) => (
                        <button
                          key={choice}
                          type="button"
                          className="bhasa-btn-ghost justify-start text-left text-sm"
                          onClick={() => void submitLocalAnswer(localCurrent, choice)}
                        >
                          {choice}
                        </button>
                      ))}
                    </div>
                  );
                }
                return (
                  <div
                    className="space-y-3 rounded-lg border p-3"
                    style={{
                      background: "var(--surface-2)",
                      borderColor: localAnswer.correct ? "var(--lime)" : "var(--accent-amber)",
                    }}
                  >
                    <p
                      className="text-sm font-medium"
                      style={{
                        color: localAnswer.correct ? "var(--lime)" : "var(--accent-amber)",
                      }}
                    >
                      {localAnswer.correct
                        ? `✓ Correct · ${localCurrent.why}`
                        : `Expected: ${localCurrent.answer} · ${localCurrent.why}`}
                    </p>
                    <button
                      type="button"
                      className="bhasa-btn-primary text-xs"
                      onClick={() => setLocalIdx((prev) => prev + 1)}
                    >
                      {localIdx + 1 < localQuestions.length ? "Next question →" : "See result →"}
                    </button>
                  </div>
                );
              })()}
            </div>
          )
        ))}
    </section>
  );
}
