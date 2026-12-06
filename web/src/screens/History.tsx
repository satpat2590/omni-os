import { useRef, useState } from "react";
import { api, type Completion, type Connection, newRequestId, Offline, type SkillTree } from "../api/client";
import type { QueuedCheckIn } from "../store/queue";
import { CREDIT_LABELS, creditOf } from "../tasks";

interface Props {
  conn: Connection;
  completions: Completion[] | null;
  skillTree?: SkillTree | null;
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

export function History({ conn, completions, skillTree, queued, canConfirm, onConfirmed }: Props) {
  const activeDomains = (skillTree?.children ?? []).filter(
    (d) =>
      d.points !== 0 || d.verified_points !== 0 || d.self_verified_points !== 0 || d.unverified_points !== 0,
  );
  return (
    <section aria-labelledby="history-title">
      <h1 id="history-title">History</h1>
      {skillTree && skillTree.completed_tasks > 0 && (
        <section aria-label="Soul Tree credit summary" className="card credit-summary">
          <div className="row between">
            <strong>Soul Tree Points</strong>
            <span>{skillTree.points} pts</span>
          </div>
          <div className="meta">
            <span className="credit verified">Verified: {skillTree.verified_points} pts</span>
            <span className="credit self_verified">Self-verified: {skillTree.self_verified_points} pts</span>
            <span className="credit unverified">Unverified: {skillTree.unverified_points} pts</span>
          </div>
          {activeDomains.length > 0 && (
            <div className="meta">
              {activeDomains.map((d) => (
                <span key={d.category ?? d.name} className="tag">
                  {d.name}: {d.verified_points} verified / {d.points} total
                </span>
              ))}
            </div>
          )}
        </section>
      )}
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
