import { Archive, Check, Pencil, Plus, Sparkles, X } from "lucide-react";
import { type FormEvent, useState } from "react";
import type { Task } from "../api/client";
import type { QueuedCheckIn } from "../store/queue";
import { arrangeToday, canCheckIn, dueLabel, routineLabel } from "../tasks";
import { domainPalette } from "../theme/domains";

interface Props {
  tasks: Task[] | null;
  queued: QueuedCheckIn[];
  canManage: boolean;
  canCheckInAtAll: boolean;
  onComplete: (task: Task) => void;
  onEdit: (task: Task) => void;
  onAdd: () => void;
  compact?: boolean;
  onArchive?: (task: Task) => void;
  onQuickAdd?: (title: string) => Promise<void>;
  onCloseDrawer?: () => void;
}

function DomainBadge({ task }: { task: Task }) {
  if (task.kind === "errand") {
    return (
      <span
        className="sanctuary-pill"
        style={{
          color: "var(--ink-muted)",
          borderColor: "var(--border-subtle)",
        }}
      >
        Errand
      </span>
    );
  }

  const firstPath = task.soul_tree_paths?.[0];
  const category = firstPath?.category ?? task.category;
  if (!category && !firstPath) return null;

  const palette = domainPalette(category);
  const leaf = firstPath?.path?.length ? firstPath.path[firstPath.path.length - 1] : null;
  const label = leaf ? `${palette.label} · ${leaf}` : palette.label;
  const [r, g, b] = palette.rgb;

  return (
    <span
      className="sanctuary-pill max-w-[14rem] truncate"
      style={{
        background: `rgba(${r}, ${g}, ${b}, 0.12)`,
        borderColor: `rgba(${r}, ${g}, ${b}, 0.28)`,
        color: "var(--ink-primary)",
      }}
      title={firstPath ? `${palette.label} → ${firstPath.path.join(" → ")}` : palette.label}
    >
      <span
        className="h-1.5 w-1.5 shrink-0 rounded-full"
        style={{ backgroundColor: palette.base, boxShadow: `0 0 8px rgba(${r}, ${g}, ${b}, 0.8)` }}
        aria-hidden="true"
      />
      <span className="truncate">{label}</span>
    </span>
  );
}

export function Today({
  tasks,
  queued,
  canManage,
  canCheckInAtAll,
  onComplete,
  onEdit,
  onAdd,
  compact = false,
  onArchive,
  onQuickAdd,
  onCloseDrawer,
}: Props) {
  const [quickTitle, setQuickTitle] = useState("");
  const [quickBusy, setQuickBusy] = useState(false);
  const [quickError, setQuickError] = useState<string | null>(null);
  const [confirmArchiveId, setConfirmArchiveId] = useState<number | null>(null);

  async function submitQuickAdd(event: FormEvent) {
    event.preventDefault();
    const title = quickTitle.trim();
    if (!title || !onQuickAdd) return;
    setQuickBusy(true);
    setQuickError(null);
    try {
      await onQuickAdd(title);
      setQuickTitle("");
    } catch (err) {
      setQuickError((err as Error).message);
    } finally {
      setQuickBusy(false);
    }
  }

  if (!tasks) {
    return (
      <section
        aria-labelledby="today-title"
        className={compact ? "p-4" : "mx-auto max-w-4xl px-4 py-6 sm:px-6"}
      >
        <div className="space-y-3">
          <div className="h-7 w-32 animate-pulse rounded-lg" style={{ background: "var(--surface-2)" }} />
          <div className="h-20 animate-pulse rounded-2xl" style={{ background: "var(--surface-1)" }} />
          <div className="h-20 animate-pulse rounded-2xl" style={{ background: "var(--surface-1)" }} />
        </div>
      </section>
    );
  }

  const today = arrangeToday(tasks);
  const waiting = new Set(queued.map((q) => q.taskId));
  const totalActive = today.routines.length + today.tasks.length + today.errands.length;

  const groups: [string, Task[], string][] = [
    ["Routines", today.routines, "No routines yet."],
    ["Tasks", today.tasks, "Nothing on your list."],
    ["Errands", today.errands, "No errands."],
  ];

  const visibleGroups = compact && totalActive > 0 ? groups.filter(([, items]) => items.length > 0) : groups;

  return (
    <section
      aria-labelledby="today-title"
      className={compact ? "flex h-full flex-col" : "mx-auto max-w-4xl px-4 py-6 pb-24 sm:px-6 md:pb-12"}
    >
      {/* Header */}
      <div
        className={
          compact
            ? "flex items-center justify-between gap-2 border-b px-4 py-3.5"
            : "mb-6 flex flex-wrap items-end justify-between gap-4"
        }
        style={compact ? { borderColor: "var(--border-subtle)" } : undefined}
      >
        <div className="min-w-0">
          {!compact && (
            <p className="sanctuary-section-label mb-1 inline-flex items-center gap-1.5">
              <Sparkles className="h-3 w-3" style={{ color: "var(--accent-emerald)" }} />
              Daily Dharma
            </p>
          )}
          <div className="flex items-baseline gap-2.5">
            <h1
              id="today-title"
              className={
                compact
                  ? "font-display text-lg font-semibold tracking-tight"
                  : "font-display text-3xl font-semibold tracking-tight"
              }
            >
              Today
            </h1>
            <span className="font-mono-num text-xs" style={{ color: "var(--ink-muted)" }}>
              {totalActive} active
            </span>
          </div>
        </div>

        <div className="flex items-center gap-2">
          {canManage && (
            <button
              type="button"
              className={compact ? "sanctuary-btn-ghost px-2.5 py-1.5 text-xs" : "sanctuary-btn-primary"}
              onClick={onAdd}
            >
              <Plus className="h-4 w-4" />
              Add task
            </button>
          )}
          {compact && onCloseDrawer && (
            <button
              type="button"
              className="sanctuary-btn-ghost px-2 py-1.5"
              onClick={onCloseDrawer}
              aria-label="Close Today drawer"
            >
              <X className="h-4 w-4" />
            </button>
          )}
        </div>
      </div>

      {/* Body container */}
      <div className={compact ? "flex-1 space-y-5 overflow-y-auto px-4 py-4" : "space-y-7"}>
        {/* Quick-add bar */}
        {canManage && onQuickAdd && (
          <form onSubmit={submitQuickAdd} className="space-y-1.5">
            <div className="flex items-center gap-2">
              <input
                type="text"
                className="sanctuary-input flex-1 text-sm"
                value={quickTitle}
                onChange={(e) => setQuickTitle(e.target.value)}
                placeholder={
                  compact ? "Quick add… (Enter)" : "Quick add a routine, task, or errand… (press Enter)"
                }
                aria-label="Quick add task"
                maxLength={255}
                disabled={quickBusy}
              />
              {quickTitle.trim() ? (
                <button
                  type="submit"
                  className="sanctuary-btn-primary shrink-0 px-3 text-xs"
                  disabled={quickBusy}
                >
                  {quickBusy ? "Adding…" : "Add"}
                </button>
              ) : (
                !compact && (
                  <button type="button" className="sanctuary-btn-ghost shrink-0 text-xs" onClick={onAdd}>
                    Details…
                  </button>
                )
              )}
            </div>
            {quickError && (
              <p role="alert" className="text-xs" style={{ color: "var(--accent-rose)" }}>
                {quickError}
              </p>
            )}
          </form>
        )}

        {/* Task groups */}
        {compact && totalActive === 0 ? (
          <div className="sanctuary-card p-6 text-center">
            <p className="font-display text-base font-medium">A clear horizon</p>
            <p className="mt-1 text-xs leading-relaxed" style={{ color: "var(--ink-secondary)" }}>
              Add a routine or task to begin growing your Soul Tree.
            </p>
          </div>
        ) : (
          visibleGroups.map(([title, items, empty]) => (
            <section key={title} aria-label={title} className="space-y-2.5">
              <div className="flex items-center justify-between">
                <h2 className="sanctuary-section-label">{title}</h2>
                {items.length > 0 && (
                  <span className="font-mono-num text-[11px]" style={{ color: "var(--ink-muted)" }}>
                    {items.length}
                  </span>
                )}
              </div>

              {items.length === 0 ? (
                <p
                  className="rounded-xl border border-dashed px-4 py-3 text-sm"
                  style={{ borderColor: "var(--border-subtle)", color: "var(--ink-muted)" }}
                >
                  {empty}
                </p>
              ) : (
                <ul className="space-y-2">
                  {items.map((task) => {
                    const label = task.kind === "routine" ? routineLabel(task) : dueLabel(task);
                    const isOverdue = label === "Overdue";
                    const isQueued = waiting.has(task.id);
                    const canDo = canCheckIn(task) && !isQueued;
                    const confirmingArchive = confirmArchiveId === task.id;

                    return (
                      <li
                        key={task.id}
                        data-testid={`task-${task.id}`}
                        className={`sanctuary-card sanctuary-card-interactive ${
                          compact ? "p-3.5" : "p-4 sm:px-5"
                        }`}
                      >
                        <div
                          className={
                            compact ? "space-y-2.5" : "flex flex-col gap-3 sm:flex-row sm:items-center"
                          }
                        >
                          <div className="min-w-0 flex-1 space-y-1.5">
                            <div
                              className="break-words text-[0.95rem] font-semibold leading-snug"
                              style={{ color: "var(--ink-primary)" }}
                            >
                              {task.title}
                            </div>

                            <div className="flex flex-wrap items-center gap-1.5">
                              <DomainBadge task={task} />
                              {label && (
                                <span
                                  className="sanctuary-pill font-mono-num"
                                  style={
                                    isOverdue
                                      ? {
                                          background: "var(--accent-amber-soft)",
                                          borderColor:
                                            "color-mix(in srgb, var(--accent-amber) 40%, transparent)",
                                          color: "var(--accent-amber)",
                                        }
                                      : undefined
                                  }
                                >
                                  {label}
                                </span>
                              )}
                              {isQueued && (
                                <span
                                  className="sanctuary-pill"
                                  style={{
                                    background: "var(--accent-sapphire-soft)",
                                    borderColor:
                                      "color-mix(in srgb, var(--accent-sapphire) 40%, transparent)",
                                    color: "var(--accent-sapphire)",
                                  }}
                                >
                                  Check-in waiting to send
                                </span>
                              )}
                            </div>
                          </div>

                          {/* Row actions */}
                          <div className="flex shrink-0 flex-wrap items-center gap-1.5">
                            {confirmingArchive && onArchive ? (
                              <>
                                <button
                                  type="button"
                                  className="sanctuary-btn-danger px-2.5 py-1 text-xs"
                                  onClick={() => {
                                    setConfirmArchiveId(null);
                                    onArchive(task);
                                  }}
                                >
                                  Archive
                                </button>
                                <button
                                  type="button"
                                  className="sanctuary-btn-ghost px-2.5 py-1 text-xs"
                                  onClick={() => setConfirmArchiveId(null)}
                                >
                                  Cancel
                                </button>
                              </>
                            ) : (
                              <>
                                {canManage && (
                                  <button
                                    type="button"
                                    className="sanctuary-btn-ghost px-2.5 py-1.5 text-xs"
                                    onClick={() => onEdit(task)}
                                    aria-label={`Edit ${task.title}`}
                                  >
                                    <Pencil className="h-3.5 w-3.5" />
                                    {!compact && <span>Edit</span>}
                                  </button>
                                )}
                                {canManage && onArchive && (
                                  <button
                                    type="button"
                                    className="sanctuary-btn-ghost px-2.5 py-1.5 text-xs"
                                    onClick={() => setConfirmArchiveId(task.id)}
                                    aria-label={`Archive ${task.title}`}
                                    title="Archive task"
                                  >
                                    <Archive className="h-3.5 w-3.5" />
                                    {!compact && <span>Archive</span>}
                                  </button>
                                )}
                                {canCheckInAtAll && (
                                  <button
                                    type="button"
                                    className="sanctuary-btn-primary px-3 py-1.5 text-xs"
                                    onClick={() => onComplete(task)}
                                    disabled={!canDo}
                                    aria-label={`Complete ${task.title}`}
                                  >
                                    <Check className="h-3.5 w-3.5" />
                                    Complete
                                  </button>
                                )}
                              </>
                            )}
                          </div>
                        </div>
                      </li>
                    );
                  })}
                </ul>
              )}
            </section>
          ))
        )}
      </div>
    </section>
  );
}
