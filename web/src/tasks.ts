// Pure helpers for laying out tasks and check-ins. No I/O, so they are unit-tested directly.
import type { Completion, CreditFilter, Task } from "./api/client";

export interface Today {
  routines: Task[];
  tasks: Task[];
  errands: Task[];
}

export function dateKey(day: Date) {
  return [
    day.getFullYear().toString().padStart(4, "0"),
    String(day.getMonth() + 1).padStart(2, "0"),
    String(day.getDate()).padStart(2, "0"),
  ].join("-");
}

function dueTime(task: Task): number {
  if (task.scheduled_on) return Date.parse(`${task.scheduled_on}T00:00:00`);
  return task.due_date ? Date.parse(task.due_date) : Number.POSITIVE_INFINITY;
}

/** Group active tasks by kind; within each group what is overdue or due soonest comes first. */
export function arrangeToday(all: Task[]): Today {
  const order = (a: Task, b: Task) => dueTime(a) - dueTime(b) || a.id - b.id;
  const active = all.filter((t) => t.is_active);
  return {
    routines: active.filter((t) => t.kind === "routine").sort(order),
    tasks: active.filter((t) => t.kind === "task").sort(order),
    errands: active.filter((t) => t.kind === "errand").sort(order),
  };
}

function sameDay(a: Date, b: Date) {
  return a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate();
}

/** "Overdue", "Due today", "Due Fri, Dec 4", or null for a task with no due date. */
export function dueLabel(task: Task, now: Date = new Date()): string | null {
  if (task.scheduled_on) {
    if (task.scheduled_on === dateKey(now)) return "Today · Anytime";
    return new Date(`${task.scheduled_on}T12:00:00`).toLocaleDateString(undefined, {
      month: "short",
      day: "numeric",
      weekday: "short",
    });
  }
  if (!task.due_date) return null;
  const due = new Date(task.due_date);
  if (due.getTime() < now.getTime()) return "Overdue";
  if (sameDay(due, now)) return "Due today";
  return `Due ${due.toLocaleDateString(undefined, { weekday: "short", month: "short", day: "numeric" })}`;
}

/** A routine's standing this period, e.g. "1 of 3 this period", or why it can't be checked in now. */
export function routineLabel(task: Task): string | null {
  const p = task.progress;
  if (!p) return null;
  const rule = task.routine;
  const tally = `${p.done} of ${p.target} this period`;
  if (p.can_check_in) return tally;
  if (rule?.starts_on && rule.starts_on >= p.end) return `Starts ${rule.starts_on}`;
  if ((rule?.starts_on || rule?.ends_on) && p.done < p.target) return `${tally} · check-in unavailable`;
  return p.done >= p.target ? `${tally} · target met` : `${tally} · done today`;
}

/** Whether the task can take a check-in now. */
export function canCheckIn(task: Task): boolean {
  return task.progress ? task.progress.can_check_in : true;
}

export const CREDIT_OPTIONS: ReadonlyArray<{ value: CreditFilter; label: string }> = [
  { value: "all", label: "All" },
  { value: "trusted", label: "Trusted" },
  { value: "verified", label: "Verified" },
];

export type Credit = "verified" | "self_verified" | "needs_owner" | "unverified";

/** How far a check-in's credit is trusted, as the owner sees it. */
export function creditOf(completion: Completion): Credit {
  if (completion.credit_state === "verified") return "verified";
  if (completion.credit_state === "self_verified") return "self_verified";
  return completion.verdict === "needs_owner" ? "needs_owner" : "unverified";
}

export const CREDIT_LABELS: Record<Credit, string> = {
  verified: "Verified",
  self_verified: "Self-verified",
  needs_owner: "Needs you",
  unverified: "Unverified",
};

export function localZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  } catch {
    return "UTC";
  }
}
