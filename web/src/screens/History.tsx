import { useEffect, useRef, useState } from "react";
import {
  api,
  type Completion,
  type Connection,
  newRequestId,
  Offline,
  type Reclassify,
  type SkillTree,
  type Task,
} from "../api/client";
import type { QueuedCheckIn } from "../store/queue";
import { CREDIT_LABELS, creditOf } from "../tasks";
import { type Picked, SoulTreePicker, tagLabel } from "./TaskForm";

interface Props {
  conn: Connection;
  completions: Completion[] | null;
  skillTree?: SkillTree | null;
  queued: QueuedCheckIn[];
  canConfirm: boolean;
  onConfirmed: (completion: Completion) => void;
  /** Whether this connection may change a task's Soul Tree node (the manage permission). */
  canManage?: boolean;
  onReclassified?: (task: Task) => void;
}

function when(iso: string) {
  return new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

function failureText(failure: unknown, offline: string) {
  return failure instanceof Offline ? offline : (failure as Error).message;
}

/**
 * Move a task to another Soul Tree node, clear it, or ask Atma to suggest again. Works on a
 * completed task too: completing a one-off archives it, and its points follow the node it is on.
 */
export function ReclassifyPanel({
  conn,
  taskId,
  title,
  onDone,
  onClose,
}: {
  conn: Connection;
  taskId: number;
  title: string;
  onDone: (task: Task) => void;
  onClose: () => void;
}) {
  const [task, setTask] = useState<Task | null>(null);
  const [picked, setPicked] = useState<Picked | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // One request id per distinct change: a retry of the same change reuses it.
  const attempt = useRef<{ key: string; body: string } | null>(null);

  useEffect(() => {
    let live = true;
    api.getTask(conn, taskId).then(
      (found) => live && setTask(found),
      (failure) => live && setError(failureText(failure, "Reading the task needs the bridge.")),
    );
    return () => {
      live = false;
    };
  }, [conn, taskId]);

  async function run(change: Reclassify) {
    const body = JSON.stringify(change);
    if (!attempt.current || attempt.current.body !== body) attempt.current = { key: newRequestId(), body };
    setBusy(true);
    setError(null);
    try {
      onDone(await api.reclassifyTask(conn, taskId, change, attempt.current.key));
    } catch (failure) {
      setError(failureText(failure, "Changing the Soul Tree node needs the bridge."));
    } finally {
      setBusy(false);
    }
  }

  const errand = task?.kind === "errand";
  const paths = task?.soul_tree_paths ?? [];
  const now = paths.length
    ? paths.map((p) => tagLabel({ category: p.category ?? "", path: p.path })).join(", ")
    : errand
      ? "An errand: no Soul Tree node"
      : "Not on the Soul Tree";

  return (
    <section className="card stack" aria-label={`Soul Tree node for ${title}`}>
      <p>
        <span className="muted">Now: </span>
        {task ? now : "Loading…"}
      </p>
      <SoulTreePicker
        conn={conn}
        title={title}
        value={picked}
        onChange={setPicked}
        legend="Move to"
        emptyHint="Pick a path, or ask Atma to suggest one again."
      />
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
      <div className="row">
        <button
          type="button"
          disabled={!picked || busy}
          onClick={() => picked && run({ action: "set", tag_id: picked.tagId })}
        >
          Move here
        </button>
        {!errand && (
          <button
            type="button"
            className="quiet"
            disabled={busy || !task}
            onClick={() => run({ action: "resuggest" })}
          >
            Suggest again
          </button>
        )}
        {!errand && paths.length > 0 && (
          <button type="button" className="quiet" disabled={busy} onClick={() => run({ action: "clear" })}>
            Clear node
          </button>
        )}
        <button type="button" className="quiet" onClick={onClose}>
          Close
        </button>
      </div>
    </section>
  );
}

function Row({
  conn,
  completion,
  canConfirm,
  onConfirmed,
  canManage,
  onReclassified,
}: {
  conn: Connection;
  completion: Completion;
  canConfirm: boolean;
  onConfirmed: Props["onConfirmed"];
  canManage: boolean;
  onReclassified?: Props["onReclassified"];
}) {
  const credit = creditOf(completion);
  const [moving, setMoving] = useState(false);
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
        {moving && (
          <ReclassifyPanel
            conn={conn}
            taskId={completion.task_id}
            title={completion.task_title}
            onDone={(task) => {
              setMoving(false);
              onReclassified?.(task);
            }}
            onClose={() => setMoving(false)}
          />
        )}
      </div>
      {canManage && !moving && (
        <div className="actions">
          <button
            type="button"
            className="quiet"
            onClick={() => setMoving(true)}
            aria-label={`Change the Soul Tree node of ${completion.task_title}`}
          >
            Soul Tree…
          </button>
        </div>
      )}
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

export function History({
  conn,
  completions,
  skillTree,
  queued,
  canConfirm,
  onConfirmed,
  canManage = false,
  onReclassified,
}: Props) {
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
              <Row
                key={c.id}
                conn={conn}
                completion={c}
                canConfirm={canConfirm}
                onConfirmed={onConfirmed}
                canManage={canManage}
                onReclassified={onReclassified}
              />
            ))}
          </ul>
        ))}
    </section>
  );
}
