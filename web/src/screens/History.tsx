import { useRef, useState } from "react";
import { api, type Completion, type Connection, newRequestId, Offline } from "../api/client";
import type { QueuedCheckIn } from "../store/queue";
import { CREDIT_LABELS, creditOf } from "../tasks";

interface Props {
  conn: Connection;
  completions: Completion[] | null | "unsupported";
  queued: QueuedCheckIn[];
  canConfirm: boolean;
  onConfirmed: (completion: Completion) => void;
}

function when(iso: string) {
  return new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

function Row({
  conn,
  completion,
  canConfirm,
  onConfirmed,
}: {
  conn: Connection;
  completion: Completion;
  canConfirm: boolean;
  onConfirmed: Props["onConfirmed"];
}) {
  const credit = creditOf(completion);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const key = useRef(newRequestId()); // the same id for every retry of this confirmation

  async function confirm() {
    setBusy(true);
    setError(null);
    try {
      const done = await api.confirm(conn, completion.id, key.current);
      onConfirmed({ ...completion, credit_state: done.credit_state, verdict: done.verdict });
    } catch (failure) {
      setError(failure instanceof Offline ? "Confirming needs the bridge." : (failure as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <li className="item" data-testid={`completion-${completion.id}`}>
      <div className="grow">
        <div className="title">{completion.task_title}</div>
        <div className="meta">
          <span className={`credit ${credit}`}>{CREDIT_LABELS[credit]}</span>
          <span>{when(completion.completed_at)}</span>
          {completion.points !== 0 && <span>{completion.points} pts</span>}
        </div>
        {completion.notes && <p className="notes">{completion.notes}</p>}
        {credit === "needs_owner" && completion.rationale && (
          <p className="muted">Waiting for you: {completion.rationale}</p>
        )}
        {error && (
          <p role="alert" className="error">
            {error}
          </p>
        )}
      </div>
      {credit === "needs_owner" && canConfirm && (
        <div className="actions">
          <button
            type="button"
            onClick={confirm}
            disabled={busy}
            aria-label={`Confirm ${completion.task_title}`}
          >
            {busy ? "Confirming…" : "Confirm"}
          </button>
        </div>
      )}
    </li>
  );
}

export function History({ conn, completions, queued, canConfirm, onConfirmed }: Props) {
  return (
    <section aria-labelledby="history-title">
      <h1 id="history-title">History</h1>
      {queued.length > 0 && (
        <section aria-label="Waiting to send" className="group">
          <h2>Waiting to send</h2>
          <ul className="list">
            {queued.map((q) => (
              <li key={q.requestId} className="item">
                <div className="grow">
                  <div className="title">{q.taskTitle}</div>
                  <div className="meta">
                    <span className="tag queued">Queued {when(q.queuedAt)}</span>
                  </div>
                </div>
              </li>
            ))}
          </ul>
        </section>
      )}
      {completions === null && <p className="muted">Loading…</p>}
      {completions === "unsupported" && <p className="muted">History needs a newer bridge.</p>}
      {Array.isArray(completions) &&
        (completions.length === 0 ? (
          <p className="muted">No check-ins yet.</p>
        ) : (
          <ul className="list">
            {completions.map((c) => (
              <Row key={c.id} conn={conn} completion={c} canConfirm={canConfirm} onConfirmed={onConfirmed} />
            ))}
          </ul>
        ))}
    </section>
  );
}
