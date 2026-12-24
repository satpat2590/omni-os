import { describe, expect, it } from "vitest";
import type { Completion, Task } from "./api/client";
import { arrangeToday, canCheckIn, creditOf, dueLabel, routineLabel } from "./tasks";

function task(over: Partial<Task>): Task {
  return { id: 1, title: "t", category: "mental", is_active: true, kind: "task", ...over } as Task;
}

describe("today", () => {
  it("groups by kind and puts what is due first", () => {
    const now = Date.now();
    const today = arrangeToday([
      task({ id: 1 }),
      task({ id: 2, due_date: new Date(now + 86400000).toISOString() }),
      task({ id: 3, due_date: new Date(now - 86400000).toISOString() }),
      task({ id: 4, kind: "routine" }),
      task({ id: 5, kind: "errand" }),
      task({ id: 6, is_active: false }),
    ]);
    expect(today.tasks.map((t) => t.id)).toEqual([3, 2, 1]);
    expect(today.routines.map((t) => t.id)).toEqual([4]);
    expect(today.errands.map((t) => t.id)).toEqual([5]);
  });

  it("labels due dates and routine progress", () => {
    const now = new Date(2026, 11, 2, 9, 0);
    expect(dueLabel(task({}), now)).toBeNull();
    expect(dueLabel(task({ due_date: new Date(2026, 11, 1).toISOString() }), now)).toBe("Overdue");
    expect(dueLabel(task({ due_date: new Date(2026, 11, 2, 18).toISOString() }), now)).toBe("Due today");
    const progress = { start: "2026-11-30", end: "2026-12-07", target: 3, done: 1, can_check_in: true };
    expect(routineLabel(task({ progress }))).toBe("1 of 3 this period");
    const doneToday = task({ progress: { ...progress, can_check_in: false } });
    expect(routineLabel(doneToday)).toBe("1 of 3 this period · done today");
    expect(canCheckIn(doneToday)).toBe(false);
    expect(
      routineLabel({
        ...doneToday,
        routine: { kind: "weekly", count: 3, timezone: "UTC", ends_on: "2026-12-01" },
      }),
    ).toBe("1 of 3 this period · check-in unavailable");
    expect(routineLabel(task({ progress: { ...progress, done: 3, can_check_in: false } }))).toContain(
      "target met",
    );
  });
});

describe("credit", () => {
  const base = { id: 1, task_id: 1, task_title: "t", completed_at: "", points: 0, source: "rest" } as const;
  it("shows what waits for the owner", () => {
    expect(creditOf({ ...base, credit_state: "unverified", verdict: "needs_owner" } as Completion)).toBe(
      "needs_owner",
    );
    expect(creditOf({ ...base, credit_state: "unverified", verdict: null } as Completion)).toBe("unverified");
    expect(creditOf({ ...base, credit_state: "self_verified", verdict: "accepted" } as Completion)).toBe(
      "self_verified",
    );
    expect(creditOf({ ...base, credit_state: "verified" } as Completion)).toBe("verified");
  });
});
