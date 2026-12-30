import { useEffect, useRef, useState } from "react";
import {
  type Drill,
  getLesson,
  question,
  type Receipt,
  type Submission,
  sessionId,
  submitLesson,
} from "../lib/lesson";
import type { HostConnection } from "../lib/storage";
import { TaskPicker } from "./StudyContext";

interface Draft {
  cards: Drill[];
  body: Submission;
}
function restore(key: string): Draft | null {
  try {
    return JSON.parse(sessionStorage.getItem(key) ?? "null");
  } catch {
    return null;
  }
}

export function Lesson({ conn, pack, onSaved }: { conn: HostConnection; pack: string; onSaved: () => void }) {
  const key = JSON.stringify(["lesson-v1", conn.bridge, conn.connectionId, pack]);
  const [draft, setDraft] = useState(() => restore(key));
  const [task, setTask] = useState<number>();
  const [receipt, setReceipt] = useState<Receipt>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [empty, setEmpty] = useState(false);
  const [hint, setHint] = useState(false);
  const composing = useRef(false);
  const index = draft?.body.attempts.length ?? 0;
  const card = draft?.cards[index];
  const prompt = card && question(card);
  const input = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (card) input.current?.focus();
  }, [card]);
  if (!conn.permissions.includes("confirm"))
    return (
      <p className="bhasa-card p-6">Pair with a connection that can confirm practice to save lessons.</p>
    );
  function remember(value: Draft | null) {
    setDraft(value);
    try {
      if (value) sessionStorage.setItem(key, JSON.stringify(value));
      else sessionStorage.removeItem(key);
    } catch {
      setError("Browser storage unavailable. Keep this tab open.");
    }
  }
  async function start() {
    setBusy(true);
    setError("");
    setEmpty(false);
    try {
      const cards = await getLesson(conn, pack);
      setReceipt(undefined);
      if (!cards.length) {
        remember(null);
        setEmpty(true);
        return;
      }
      remember({
        cards,
        body: {
          session_id: sessionId(),
          dharma_task_id: task,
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
  }
  async function save(body: Submission) {
    setBusy(true);
    setError("");
    try {
      const result = await submitLesson(conn, body);
      setReceipt(result);
      setTask(undefined);
      try {
        sessionStorage.removeItem(key);
      } catch {
        setError("Saved on the host. Could not clear the browser draft.");
      }
      onSaved();
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }
  function answer(response: string) {
    if (!draft || !card || busy || !response) return;
    const attempt = {
      item_id: card.item_id,
      response,
      hint_used: hint,
      form_id: card.drill_preview?.form_id,
    };
    const body = { ...draft.body, attempts: [...draft.body.attempts, attempt] };
    remember({ ...draft, body });
    setHint(false);
    if (body.attempts.length === draft.cards.length) void save(body);
  }
  const next = receipt?.results
    .map((r) => r.due_at)
    .filter((d): d is string => !!d)
    .sort()[0];
  return (
    <section className="bhasa-card space-y-4 p-6" aria-label="Practice">
      <h2 className="bhasa-cap">
        Practice · {card && draft ? `${index + 1} of ${draft.cards.length} · ${card.reason}` : "Quick lesson"}
      </h2>
      {error && <p role="alert">{error}</p>}
      {receipt && draft ? (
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
          {next && <p>Next review for this lesson · {new Date(next).toLocaleString()}</p>}
        </div>
      ) : draft && prompt && card ? (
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
            <span aria-live="polite" className="block text-2xl" lang={pack}>
              {prompt.text}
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
                if (e.key === "Enter" && (e.nativeEvent.isComposing || e.keyCode === 229)) e.preventDefault();
              }}
            />
          </label>
          {hint && <p role="status">{prompt.hint}</p>}
          <div className="flex gap-3">
            <button className="bhasa-btn-primary" type="submit">
              {index + 1 === draft.cards.length ? "Save lesson" : "Next"}
            </button>
            {prompt.hint && !hint && (
              <button className="bhasa-btn-ghost" type="button" onClick={() => setHint(true)}>
                Hint
              </button>
            )}
          </div>
        </form>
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
        <p>
          {empty
            ? "No vocabulary or grammar cards are due."
            : "Up to five words, gap fills or word forms. Check your answers together at the end."}
        </p>
      )}
      {(!draft || receipt) && <TaskPicker conn={conn} choose={setTask} />}
      {(!draft || receipt) && (
        <button type="button" disabled={busy} className="bhasa-btn-primary" onClick={() => void start()}>
          {busy ? "Loading…" : receipt ? "Next lesson" : empty ? "Check again" : "Start lesson"}
        </button>
      )}
    </section>
  );
}
