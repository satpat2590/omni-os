import { describe, expect, it } from "vitest";
import type { Task } from "./api/client";
import { dueRoutines, noticeKey } from "./dueRoutines";

function routine(partial: Partial<Task> & Pick<Task, "id" | "title">): Task {
  return {
    kind: "routine",
    is_active: true,
    ...partial,
  };
}

describe("dueRoutines", () => {
  const now = new Date("2026-12-26T09:00:00");

  it("keeps active routines that can still be checked in today", () => {
    const due = dueRoutines(
      [
        routine({
          id: 1,
          title: "Piano",
          progress: { start: "2026-12-26", end: "2026-12-27", target: 1, done: 0, can_check_in: true },
        }),
        routine({
          id: 2,
          title: "Done today",
          progress: { start: "2026-12-26", end: "2026-12-27", target: 1, done: 1, can_check_in: false },
        }),
        { id: 3, title: "Errand", kind: "errand", is_active: true },
      ],
      now,
    );
    expect(due.map((task) => task.id)).toEqual([1]);
  });

  it("builds a per-day notice key", () => {
    expect(noticeKey(routine({ id: 9, title: "Run" }), now)).toBe("2026-12-26:9");
  });
});
