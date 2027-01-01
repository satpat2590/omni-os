import { CheckCircle2, Volume2 } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { OfflineError } from "../lib/api";
import {
  checkCardLocally,
  type Drill,
  getLesson,
  question,
  type Receipt,
  type Submission,
  sessionId,
  submitLesson,
} from "../lib/lesson";
import { enqueue } from "../lib/outbox";
import { hasLocalVoiceForLocale, speakLocalText } from "../lib/pitch";
import type { HostConnection } from "../lib/storage";
import { checkInDharmaTask, TaskPicker } from "./StudyContext";

interface Draft {
  cards: Drill[];
  body: Submission;
}
function restore(key: string): Draft | null {
  try {
    return JSON.parse(localStorage.getItem(key) ?? "null");
  } catch {
    return null;
  }
}

export interface LessonUnitScope {
  id: string;
  title: string;
  itemIds: string[];
  level?: string;
}

export interface LessonNextStep {
  label: string;
  onContinue: () => void;
}

export function Lesson({
  conn,
  pack,
  onSaved,
  backup,
  unit,
  autoStart = false,
  practiceAgain = false,
  nextStep,
  onBackToRoadmap,
  linkedTaskId,
  linkedTaskTitle,
  hideTaskPicker = false,
}: {
  conn: HostConnection;
  pack: string;
  onSaved: () => void;
  backup?: { scope: string; hash: string };
  unit?: LessonUnitScope;
  autoStart?: boolean;
  practiceAgain?: boolean;
  nextStep?: LessonNextStep;
  onBackToRoadmap?: () => void;
  linkedTaskId?: number;
  linkedTaskTitle?: string;
  hideTaskPicker?: boolean;
}) {
  const key = JSON.stringify([
    "lesson-v2",
    backup?.scope ?? conn.connectionId,
    conn.bridge,
    pack,
    backup?.hash,
    unit?.id ?? "all",
  ]);
  const [draft, setDraft] = useState(() => restore(key));
  const [localTask, setLocalTask] = useState<number>();
  const effectiveTask = linkedTaskId ?? localTask;
  const [receipt, setReceipt] = useState<Receipt>();
  const [lastSessionId, setLastSessionId] = useState<string>("");
  const [checkedIn, setCheckedIn] = useState(false);
  const [checkingIn, setCheckingIn] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [empty, setEmpty] = useState(false);
  const [hint, setHint] = useState(false);
  const [teachCards, setTeachCards] = useState<Drill[]>([]);
  const [teachIndex, setTeachIndex] = useState(0);
  const [feedback, setFeedback] = useState<{
    cardIndex: number;
    verifiable: boolean;
    correct: boolean;
    expected: string;
    response: string;
  } | null>(null);
  const [cardResults, setCardResults] = useState<("correct" | "review" | "recorded")[]>([]);
  const composing = useRef(false);
  const autoStartedRef = useRef(false);
  const index = draft?.body.attempts.length ?? 0;
  const displayIndex = feedback ? feedback.cardIndex : index;
  const card = draft?.cards[displayIndex];
  const prompt = card && question(card);
  const input = useRef<HTMLInputElement>(null);
  const continueBtn = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (feedback) {
      continueBtn.current?.focus();
    } else if (card) {
      input.current?.focus();
    }
  }, [card, feedback]);

  const remember = useCallback(
    (value: Draft | null, expected = receipt ? null : (draft?.body ?? null)) => {
      const current = restore(key);
      if (JSON.stringify(current?.body ?? null) !== JSON.stringify(expected)) {
        setReceipt(undefined);
        setFeedback(null);
        setCardResults([]);
        setDraft(current);
        setError("Lesson changed in another tab. Check the current question before answering.");
        return false;
      }
      setDraft(value);
      try {
        if (value) localStorage.setItem(key, JSON.stringify(value));
        else localStorage.removeItem(key);
      } catch {
        setError("Browser storage unavailable. Keep this tab open.");
      }
      return true;
    },
    [draft?.body, key, receipt],
  );

  const start = useCallback(
    async (overridePracticeAgain?: boolean) => {
      setBusy(true);
      setError("");
      setEmpty(false);
      setCheckedIn(false);
      try {
        const cards = await getLesson(
          conn,
          pack,
          unit
            ? {
                itemIds: unit.itemIds,
                level: unit.level,
                limit: 8,
                practiceAgain: overridePracticeAgain ?? practiceAgain,
              }
            : undefined,
        );
        setReceipt(undefined);
        setFeedback(null);
        setCardResults([]);
        if (!cards.length) {
          remember(null);
          setTeachCards([]);
          setTeachIndex(0);
          setEmpty(true);
          return;
        }
        const toTeach = cards.filter((c) => {
          if (c.reason !== "new") return false;
          const p = c.item.payload;
          return Boolean(p.reading || p.phonetic_hint || p.example || p.meaning || p.translation);
        });
        setTeachCards(toTeach);
        setTeachIndex(0);
        remember({
          cards,
          body: {
            session_id: sessionId(),
            dharma_task_id: effectiveTask,
            pack_id: pack,
            modality: "practice",
            attempts: [],
          },
        });
      } catch (e) {
        setError(String(e));
      } finally {
        setBusy(false);
      }
    },
    [conn, effectiveTask, pack, practiceAgain, remember, unit],
  );

  useEffect(() => {
    if (autoStart && !autoStartedRef.current && !draft && conn.permissions.includes("confirm")) {
      autoStartedRef.current = true;
      void start();
    }
  }, [autoStart, conn.permissions, draft, start]);

  if (!conn.permissions.includes("confirm"))
    return (
      <p className="bhasa-card p-6">Pair with a connection that can confirm practice to save lessons.</p>
    );

  async function save(body: Submission) {
    setBusy(true);
    setError("");
    try {
      const result = await submitLesson(conn, body);
      setReceipt(result);
      setLastSessionId(body.session_id);
      if (linkedTaskId === undefined) setLocalTask(undefined);
      try {
        if (restore(key)?.body.session_id === body.session_id) localStorage.removeItem(key);
      } catch {
        setError("Saved on the host. Could not clear the browser draft.");
      }
      onSaved();
    } catch (e) {
      if (e instanceof OfflineError && backup) {
        try {
          await enqueue(backup.scope, backup.hash, body);
          if (linkedTaskId === undefined) setLocalTask(undefined);
          remember(null, body);
          setError("Lesson saved on device. Reconnect to sync and update your schedule.");
          onSaved();
        } catch {
          setError("Save failed. Check device storage and retry.");
        }
      } else setError(String(e));
    } finally {
      setBusy(false);
    }
  }

  async function handleDharmaCheckIn() {
    if (!effectiveTask || !lastSessionId || !receipt || checkingIn || checkedIn) return;
    setCheckingIn(true);
    try {
      const summary = `${unit ? unit.title : "Bhasa lesson"} (${receipt.correct_count}/${receipt.results.length} correct)`;
      await checkInDharmaTask(conn, effectiveTask, lastSessionId, summary);
      setCheckedIn(true);
      onSaved();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not log Dharma check-in.");
    } finally {
      setCheckingIn(false);
    }
  }

  function answer(response: string) {
    if (!draft || !card || busy || !response || feedback) return;
    const check = checkCardLocally(card, response);
    const attempt = {
      item_id: card.item_id,
      response,
      hint_used: hint,
      form_id: card.drill_preview?.form_id,
    };
    const body = {
      ...draft.body,
      dharma_task_id: draft.body.dharma_task_id ?? effectiveTask,
      attempts: [...draft.body.attempts, attempt],
    };
    if (!remember({ ...draft, body })) return;
    setHint(false);
    setCardResults((prev) => {
      const nextResults = [...prev];
      nextResults[index] = check.verifiable ? (check.correct ? "correct" : "review") : "recorded";
      return nextResults;
    });
    setFeedback({
      cardIndex: index,
      verifiable: check.verifiable,
      correct: check.correct,
      expected: check.expected,
      response,
    });
  }

  function advanceFromFeedback() {
    if (!draft || !feedback) return;
    const body = draft.body;
    setFeedback(null);
    if (body.attempts.length === draft.cards.length) {
      void save(body);
    }
  }
  const next = receipt?.results
    .map((r) => r.due_at)
    .filter((d): d is string => !!d)
    .sort()[0];
  const headingLabel = unit ? unit.title : "Quick lesson";

  const activeTeachCard =
    draft && !receipt && !feedback && index === 0 && teachIndex < teachCards.length
      ? teachCards[teachIndex]
      : undefined;

  return (
    <section className="bhasa-card space-y-4 p-6" aria-label="Practice">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="bhasa-cap">
          Practice ·{" "}
          {activeTeachCard
            ? `Meet new item · ${teachIndex + 1} of ${teachCards.length}`
            : card && draft
              ? `${displayIndex + 1} of ${draft.cards.length} · ${card.reason}`
              : headingLabel}
        </h2>
        {linkedTaskTitle && (
          <span className="font-mono text-xs" style={{ color: "var(--lime)" }}>
            Dharma · {linkedTaskTitle}
          </span>
        )}
      </div>
      {draft && !receipt && !activeTeachCard && draft.cards.length > 0 && (
        <div
          className="flex gap-1.5"
          role="progressbar"
          aria-label="Lesson progress"
          aria-valuenow={draft.body.attempts.length}
          aria-valuemin={0}
          aria-valuemax={draft.cards.length}
        >
          {draft.cards.map((c, i) => {
            const state = cardResults[i];
            const isActive = i === displayIndex;
            const bg =
              state === "correct" || state === "recorded"
                ? "var(--lime)"
                : state === "review"
                  ? "var(--accent-amber)"
                  : isActive
                    ? "rgba(159, 232, 112, 0.45)"
                    : "rgba(255, 255, 255, 0.12)";
            return (
              <span
                key={`${c.item_id}:${c.drill_preview?.form_id ?? c.kind}`}
                className="h-1.5 flex-1 rounded-full transition-colors"
                style={{ background: bg }}
              />
            );
          })}
        </div>
      )}
      {error && <p role="alert">{error}</p>}
      {activeTeachCard ? (
        (() => {
          const tp = activeTeachCard.item.payload;
          const headline = tp.glyph ?? tp.written ?? tp.lemma ?? tp.prompt ?? activeTeachCard.item_id;
          return (
            <section className="space-y-4" aria-label="Teach-first card">
              <div className="flex flex-wrap items-center gap-4">
                <span className="text-4xl font-semibold" lang={pack}>
                  {headline}
                </span>
                {tp.reading && (
                  <span
                    className="rounded-lg px-3 py-1 font-mono text-base font-semibold"
                    style={{ background: "var(--surface-active)", color: "var(--lime)" }}
                  >
                    {tp.reading}
                  </span>
                )}
                {hasLocalVoiceForLocale(pack) && (
                  <button
                    type="button"
                    aria-label="Speak item"
                    className="bhasa-btn-ghost px-2 py-1 text-xs"
                    onClick={() => speakLocalText(String(headline), pack)}
                  >
                    <Volume2 className="h-3.5 w-3.5" aria-hidden="true" />
                  </button>
                )}
              </div>
              {(tp.meaning || tp.translation) && (
                <p className="text-base font-medium">{tp.meaning ?? tp.translation}</p>
              )}
              {tp.phonetic_hint && (
                <p className="text-sm" style={{ color: "var(--ink)" }}>
                  {tp.phonetic_hint}
                </p>
              )}
              {tp.example && (
                <p className="text-xs" style={{ color: "var(--ink-muted)" }}>
                  Example: {tp.example}
                </p>
              )}
              {tp.strokes && tp.strokes.length > 0 && (
                <div className="flex items-center gap-3">
                  <svg
                    viewBox="0 0 100 100"
                    className="h-16 w-16 rounded-lg bg-white p-1"
                    role="img"
                    aria-label={`Stroke preview for ${headline}`}
                  >
                    <g
                      fill="none"
                      stroke="#172e41"
                      strokeWidth="5"
                      strokeLinecap="round"
                      strokeLinejoin="round"
                    >
                      {tp.strokes.map((d) => (
                        <path key={d} d={d} />
                      ))}
                    </g>
                  </svg>
                  <span className="text-xs" style={{ color: "var(--ink-muted)" }}>
                    {tp.strokes.length} strokes
                  </span>
                </div>
              )}
              <div className="flex flex-wrap gap-2 pt-1">
                <button
                  type="button"
                  className="bhasa-btn-primary"
                  onClick={() => setTeachIndex((prev) => prev + 1)}
                >
                  {teachIndex + 1 < teachCards.length ? "Got it →" : "Start quiz →"}
                </button>
                <button
                  type="button"
                  className="bhasa-btn-ghost text-xs"
                  onClick={() => setTeachIndex(teachCards.length)}
                >
                  Skip intro — quiz me
                </button>
              </div>
            </section>
          );
        })()
      ) : receipt && draft ? (
        <div className="space-y-4" role="status">
          <h3 className="text-xl font-semibold">
            Saved · {receipt.correct_count} of {receipt.results.length} correct
          </h3>
          {receipt.results.map((r, i) => (
            <div key={r.item_id} className="border-b border-current/10 pb-2">
              <p>{question(draft.cards[i])?.text}</p>
              <p className="text-sm">
                {r.correct ? "Correct" : "Review"} · {draft.body.attempts[i]?.response}
                {!r.correct && ` → ${r.expected}`}
              </p>
            </div>
          ))}
          {next && <p className="text-sm">Next review for this lesson · {new Date(next).toLocaleString()}</p>}
          {effectiveTask && conn.permissions.includes("check_in") && (
            <div>
              {checkedIn ? (
                <p className="inline-flex items-center gap-1.5 text-sm" style={{ color: "var(--lime)" }}>
                  <CheckCircle2 className="h-4 w-4" aria-hidden="true" />
                  Checked in on Dharma{linkedTaskTitle ? ` (${linkedTaskTitle})` : ""}
                </p>
              ) : (
                <button
                  type="button"
                  className="bhasa-btn-ghost text-xs"
                  disabled={checkingIn}
                  onClick={() => void handleDharmaCheckIn()}
                >
                  {checkingIn
                    ? "Logging check-in…"
                    : `Log check-in on Dharma${linkedTaskTitle ? `: ${linkedTaskTitle}` : ""}`}
                </button>
              )}
            </div>
          )}
        </div>
      ) : draft && prompt && card ? (
        feedback ? (
          <div
            className="space-y-4 rounded-xl border p-4"
            role="status"
            style={{
              background: "var(--surface-2)",
              borderColor: !feedback.verifiable || feedback.correct ? "var(--lime)" : "var(--accent-amber)",
            }}
          >
            <div className="space-y-1">
              <p className="text-xs font-mono" style={{ color: "var(--ink-muted)" }}>
                {prompt.title} · <span lang={pack}>{prompt.text}</span>
              </p>
              <p
                className="text-base font-semibold"
                style={{
                  color: !feedback.verifiable || feedback.correct ? "var(--lime)" : "var(--accent-amber)",
                }}
              >
                {!feedback.verifiable
                  ? `✓ Recorded · ${feedback.response}`
                  : feedback.correct
                    ? `✓ Correct · ${feedback.response}`
                    : `Review · Expected: ${feedback.expected}`}
              </p>
              {feedback.verifiable && !feedback.correct && (
                <p className="text-xs" style={{ color: "var(--ink-muted)" }}>
                  Your answer: {feedback.response}
                </p>
              )}
            </div>
            <button
              ref={continueBtn}
              type="button"
              className="bhasa-btn-primary"
              onClick={advanceFromFeedback}
            >
              {draft.body.attempts.length === draft.cards.length ? "Finish & save →" : "Continue →"}
            </button>
          </div>
        ) : (
          <form
            className="space-y-4"
            onSubmit={(e) => {
              e.preventDefault();
              if (composing.current) return;
              const field = e.currentTarget.elements.namedItem("answer") as HTMLInputElement;
              if (!field.value.trim()) return;
              answer(field.value.trim());
              field.value = "";
              field.focus();
            }}
          >
            <label className="block space-y-2">
              <span className="block text-sm">{prompt.title}</span>
              <span className="flex flex-wrap items-center gap-2">
                <span aria-live="polite" className="text-2xl" lang={pack}>
                  {prompt.text}
                </span>
                {prompt.text && hasLocalVoiceForLocale(pack) && (
                  <button
                    type="button"
                    aria-label="Speak prompt"
                    className="bhasa-btn-ghost px-2 py-1 text-xs"
                    onClick={() => speakLocalText(String(prompt.text), pack)}
                  >
                    <Volume2 className="h-3.5 w-3.5" aria-hidden="true" />
                  </button>
                )}
              </span>
              <input
                ref={input}
                name="answer"
                required
                maxLength={500}
                className="bhasa-input"
                autoComplete="off"
                onCompositionStart={() => {
                  composing.current = true;
                }}
                onCompositionEnd={() => {
                  composing.current = false;
                }}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && (e.nativeEvent.isComposing || e.keyCode === 229))
                    e.preventDefault();
                }}
              />
            </label>
            {hint && <p role="status">{prompt.hint}</p>}
            <div className="flex gap-3">
              <button className="bhasa-btn-primary" type="submit">
                {index + 1 === draft.cards.length ? "Check & finish" : "Check"}
              </button>
              {prompt.hint && !hint && (
                <button className="bhasa-btn-ghost" type="button" onClick={() => setHint(true)}>
                  Hint
                </button>
              )}
            </div>
          </form>
        )
      ) : draft ? (
        <button
          type="button"
          disabled={busy}
          className="bhasa-btn-primary"
          onClick={() => void save(draft.body)}
        >
          {busy ? "Saving…" : "Retry save"}
        </button>
      ) : (
        <p className="text-sm" style={{ color: "var(--ink-muted)" }}>
          {empty
            ? "No vocabulary or grammar cards are due."
            : unit
              ? `Practice the characters, words, and grammar patterns in ${unit.title}.`
              : "Up to five due or new words, gap fills, or word forms. Check your answers together at the end."}
        </p>
      )}
      {(!draft || receipt) && !hideTaskPicker && linkedTaskId === undefined && (
        <TaskPicker conn={conn} pack={pack} value={localTask} choose={setLocalTask} />
      )}
      {(!draft || receipt) && (
        <div className="flex flex-wrap gap-2">
          {unit && nextStep && (receipt || empty) ? (
            <>
              <button
                type="button"
                disabled={busy}
                className="bhasa-btn-primary"
                onClick={nextStep.onContinue}
              >
                {nextStep.label}
              </button>
              <button
                type="button"
                disabled={busy}
                className="bhasa-btn-ghost"
                onClick={() => void start(true)}
              >
                {busy ? "Loading…" : "Practice unit again"}
              </button>
              {onBackToRoadmap && (
                <button type="button" disabled={busy} className="bhasa-btn-ghost" onClick={onBackToRoadmap}>
                  Back to roadmap
                </button>
              )}
            </>
          ) : (
            <button
              type="button"
              disabled={busy}
              className="bhasa-btn-primary"
              onClick={() => void start(false)}
            >
              {busy
                ? "Loading…"
                : receipt
                  ? unit
                    ? "Continue unit"
                    : "Next lesson"
                  : empty
                    ? "Check again"
                    : "Start lesson"}
            </button>
          )}
        </div>
      )}
    </section>
  );
}
