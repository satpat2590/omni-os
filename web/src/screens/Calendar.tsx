import { Check, ChevronLeft, ChevronRight, Pencil, Plus } from "lucide-react";
import { useEffect, useState } from "react";
import { api, type CalendarItem, type Connection, type Task } from "../api/client";
import { canCheckIn, dateKey, localZone } from "../tasks";

export type CalendarView = { mode: "List" | "Day" | "Week"; day: Date };

function shift(date: Date, n: number) {
  return new Date(date.getFullYear(), date.getMonth(), date.getDate() + n, 12);
}

interface Props {
  conn: Connection;
  tasks: Task[] | null;
  pending: number[];
  view: CalendarView;
  setView: (view: CalendarView) => void;
  onAdd?: (day: string) => void;
  onEdit?: (task: Task) => void;
  onComplete?: (task: Task) => void;
}

export function Calendar({ conn, tasks, pending, view, setView, onAdd, onEdit, onComplete }: Props) {
  const { day, mode } = view;
  const days = mode === "Week" ? 7 : 1;
  const first = shift(day, days === 7 ? -((day.getDay() + 6) % 7) : 0);
  const start = dateKey(first);
  const [data, setData] = useState<CalendarItem[] | null>(null);
  const [error, setError] = useState(false);
  const [retry, setRetry] = useState(0);
  const [today, setToday] = useState(() => dateKey(new Date()));
  useEffect(() => {
    const timer = window.setInterval(() => setToday(dateKey(new Date())), 30000);
    return () => window.clearInterval(timer);
  }, []);
  // Re-fetch after a check-in, task edit, or the local date rolls over.
  // biome-ignore lint/correctness/useExhaustiveDependencies: retry and midnight invalidate the same date range.
  useEffect(() => {
    if (mode === "List" || !tasks) return;
    let live = true;
    setError(false);
    setData(null);
    api.calendar(conn, start, days, localZone()).then(
      (items) => {
        if (live) setData(items);
      },
      () => {
        if (live) setError(true);
      },
    );
    return () => {
      live = false;
    };
  }, [conn, start, days, mode, tasks, retry, today]);
  const dates = Array.from({ length: days }, (_, n) => shift(first, n));
  const goals = data?.filter((i) => i.weekly) ?? [];
  const heading = new Intl.DateTimeFormat(undefined, {
    day: "numeric",
    month: "short",
    year: "numeric",
  }).formatRange(first, shift(first, days - 1));
  function row(item: CalendarItem) {
    const task = tasks?.find((t) => t.id === item.task_id);
    const complete = item.done >= item.target;
    const canDo =
      task && onComplete && !complete && !pending.includes(task.id) && canCheckIn(task) && item.current;
    return (
      <li
        key={item.task_id}
        className="flex items-center gap-2 rounded-lg px-3 py-2"
        style={{ background: "var(--surface-2)" }}
      >
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-x-2 text-xs" style={{ color: "var(--ink-muted)" }}>
            <span className="capitalize">{item.kind}</span>
            <span className="font-mono-num">
              {item.weekly
                ? `${item.done} / ${item.target} days`
                : item.at
                  ? new Date(item.at).toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" })
                  : "Anytime"}
            </span>
          </div>
          <span className="block break-words text-sm font-medium">{item.title}</span>
        </div>
        {complete && (
          <span className="inline-flex items-center gap-1 text-xs" style={{ color: "var(--lime)" }}>
            <Check size={15} />
            Done
          </span>
        )}
        {task && onEdit && (
          <button
            type="button"
            className="sanctuary-btn-ghost p-2"
            aria-label={`Edit ${item.title}`}
            onClick={() => onEdit(task)}
          >
            <Pencil size={14} />
          </button>
        )}
        {canDo && (
          <button
            type="button"
            className="sanctuary-btn-primary p-2"
            aria-label={`Complete ${item.title}`}
            onClick={() => onComplete(task)}
          >
            <Check size={16} />
          </button>
        )}
      </li>
    );
  }
  return (
    <section aria-label="Dharma calendar" className="mx-auto max-w-4xl px-4 pt-5 sm:px-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex gap-1 rounded-xl p-1" style={{ background: "var(--surface-2)" }}>
          {(["List", "Day", "Week"] as const).map((m) => (
            <button
              key={m}
              type="button"
              aria-pressed={mode === m}
              className="rounded-lg px-4 py-1.5 text-sm font-medium"
              style={
                mode === m
                  ? { background: "var(--surface-active)", color: "var(--lime)" }
                  : { color: "var(--ink-secondary)" }
              }
              onClick={() => setView({ day, mode: m })}
            >
              {m}
            </button>
          ))}
        </div>
        {mode !== "List" && (
          <div className="flex items-center gap-2">
            <button
              className="sanctuary-btn-ghost p-2"
              type="button"
              aria-label={`Previous ${mode}`}
              onClick={() => setView({ day: shift(day, -days), mode })}
            >
              <ChevronLeft size={16} />
            </button>
            <button
              className="sanctuary-btn-ghost px-3 py-2 text-xs"
              type="button"
              onClick={() => setView({ day: new Date(), mode })}
            >
              Today
            </button>
            <button
              className="sanctuary-btn-ghost p-2"
              type="button"
              aria-label={`Next ${mode}`}
              onClick={() => setView({ day: shift(day, days), mode })}
            >
              <ChevronRight size={16} />
            </button>
          </div>
        )}
      </div>
      {mode !== "List" && (
        <div className="mt-6 space-y-5 pb-24">
          <h1 className="text-2xl font-semibold tracking-tight">{heading}</h1>
          {error ? (
            <p role="alert">
              Calendar unavailable.{" "}
              <button type="button" className="underline" onClick={() => setRetry((n) => n + 1)}>
                Try again
              </button>
            </p>
          ) : !data ? (
            <p role="status">Loading calendar…</p>
          ) : (
            <>
              {goals.length > 0 && (
                <div className="space-y-2">
                  <h2 className="studio-cap">Flexible this week</h2>
                  <ul className="space-y-2">{goals.map(row)}</ul>
                </div>
              )}
              <div>
                {dates.map((date) => {
                  const key = dateKey(date);
                  const items = data.filter((i) => !i.weekly && i.day === key);
                  const label = date.toLocaleDateString(undefined, {
                    weekday: "short",
                    month: "short",
                    day: "numeric",
                  });
                  return (
                    <section
                      key={key}
                      aria-label={label}
                      className="grid gap-3 border-t py-4 sm:grid-cols-[9rem_minmax(0,1fr)]"
                      style={{ borderColor: "var(--border-subtle)" }}
                    >
                      <div className="flex items-center justify-between gap-1 self-start">
                        <h2
                          className="text-sm font-semibold"
                          style={{ color: key === today ? "var(--lime)" : "var(--ink-primary)" }}
                        >
                          <button type="button" onClick={() => setView({ mode: "Day", day: date })}>
                            {label}
                          </button>
                        </h2>
                        {onAdd && (
                          <button
                            type="button"
                            aria-label={`Add on ${label}`}
                            onClick={() => onAdd(key)}
                            className="sanctuary-btn-ghost p-2"
                          >
                            <Plus size={15} />
                          </button>
                        )}
                      </div>
                      {items.length ? (
                        <ul className="space-y-2">{items.map(row)}</ul>
                      ) : (
                        <p className="py-2 text-sm" style={{ color: "var(--ink-muted)" }}>
                          Nothing scheduled
                        </p>
                      )}
                    </section>
                  );
                })}
              </div>
            </>
          )}
        </div>
      )}
    </section>
  );
}
