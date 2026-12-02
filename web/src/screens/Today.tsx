import type { Task } from "../api/client";
import type { QueuedCheckIn } from "../store/queue";
import { arrangeToday, canCheckIn, dueLabel, routineLabel } from "../tasks";

interface Props {
  tasks: Task[] | null;
  queued: QueuedCheckIn[];
  canManage: boolean;
  canCheckInAtAll: boolean;
  onComplete: (task: Task) => void;
  onEdit: (task: Task) => void;
  onAdd: () => void;
}

export function Today({ tasks, queued, canManage, canCheckInAtAll, onComplete, onEdit, onAdd }: Props) {
  if (!tasks) return <p className="muted">Loading…</p>;
  const today = arrangeToday(tasks);
  const waiting = new Set(queued.map((q) => q.taskId));
  const groups: [string, Task[], string][] = [
    ["Routines", today.routines, "No routines yet."],
    ["Tasks", today.tasks, "Nothing on your list."],
    ["Errands", today.errands, "No errands."],
  ];

  return (
    <section aria-labelledby="today-title">
      <div className="row between">
        <h1 id="today-title">Today</h1>
        {canManage && (
          <button type="button" onClick={onAdd}>
            Add task
          </button>
        )}
      </div>
      {groups.map(([title, items, empty]) => (
        <section key={title} aria-label={title} className="group">
          <h2>{title}</h2>
          {items.length === 0 ? (
            <p className="muted">{empty}</p>
          ) : (
            <ul className="list">
              {items.map((task) => {
                const label = task.kind === "routine" ? routineLabel(task) : dueLabel(task);
                return (
                  <li key={task.id} className="item" data-testid={`task-${task.id}`}>
                    <div className="grow">
                      <div className="title">{task.title}</div>
                      <div className="meta">
                        {label && <span className={label === "Overdue" ? "tag warn" : "tag"}>{label}</span>}
                        {waiting.has(task.id) && <span className="tag queued">Check-in waiting to send</span>}
                      </div>
                    </div>
                    <div className="actions">
                      {canManage && (
                        <button
                          type="button"
                          className="quiet"
                          onClick={() => onEdit(task)}
                          aria-label={`Edit ${task.title}`}
                        >
                          Edit
                        </button>
                      )}
                      {canCheckInAtAll && (
                        <button
                          type="button"
                          onClick={() => onComplete(task)}
                          disabled={!canCheckIn(task) || waiting.has(task.id)}
                          aria-label={`Complete ${task.title}`}
                        >
                          Complete
                        </button>
                      )}
                    </div>
                  </li>
                );
              })}
            </ul>
          )}
        </section>
      ))}
    </section>
  );
}
