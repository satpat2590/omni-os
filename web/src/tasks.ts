// Pure helpers for laying out tasks and check-ins. No I/O, so they are unit-tested directly.
import type { Completion, Task } from "./api/client";

export interface Today {
  routines: Task[];
  tasks: Task[];
  errands: Task[];
}

function dueTime(task: Task): number {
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
  const tally = `${p.done} of ${p.target} this period`;
  if (p.can_check_in) return tally;
  return p.done >= p.target ? `${tally} · target met` : `${tally} · done today`;
}

/** Whether the task can take a check-in now. */
export function canCheckIn(task: Task): boolean {
  return task.progress ? task.progress.can_check_in : true;
}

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
