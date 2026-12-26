import type { Task } from "./api/client";
import { dateKey } from "./tasks";

const PREF_KEY = "omni:due-routine-notifications";
const SENT_KEY = "omni:due-routine-notified";

export function notificationsEnabled(): boolean {
  try {
    return window.localStorage.getItem(PREF_KEY) !== "0";
  } catch {
    return true;
  }
}

export function setNotificationsEnabled(enabled: boolean): void {
  try {
    window.localStorage.setItem(PREF_KEY, enabled ? "1" : "0");
  } catch {
    // Private mode can refuse storage; the in-memory default stays on.
  }
}

/** Active routines that still need a check-in today. */
export function dueRoutines(tasks: Task[], now: Date = new Date()): Task[] {
  const today = dateKey(now);
  return tasks.filter((task) => {
    if (!task.is_active || task.kind !== "routine") return false;
    if (task.progress && !task.progress.can_check_in) return false;
    if (task.scheduled_on && task.scheduled_on > today) return false;
    if (task.due_date) {
      const due = new Date(task.due_date);
      if (due.getTime() > now.getTime() && dateKey(due) !== today) return false;
    }
    return true;
  });
}

export function noticeKey(task: Task, now: Date = new Date()): string {
  return `${dateKey(now)}:${task.id}`;
}

export function alreadyNotified(task: Task, now: Date = new Date()): boolean {
  try {
    const raw = window.localStorage.getItem(SENT_KEY);
    const sent = raw ? (JSON.parse(raw) as string[]) : [];
    return sent.includes(noticeKey(task, now));
  } catch {
    return false;
  }
}

export function markNotified(task: Task, now: Date = new Date()): void {
  try {
    const raw = window.localStorage.getItem(SENT_KEY);
    const sent = raw ? (JSON.parse(raw) as string[]) : [];
    const key = noticeKey(task, now);
    const next = [...sent.filter((item) => item.startsWith(dateKey(now))), key];
    window.localStorage.setItem(SENT_KEY, JSON.stringify(next));
  } catch {
    // Ignore storage failures; a duplicate notice is better than a crash.
  }
}
