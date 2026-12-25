import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { api, type Connection, type Task } from "../api/client";
import { TaskForm } from "./TaskForm";

afterEach(() => vi.restoreAllMocks());

it("preserves legacy recurrence and the timed deadline on a title edit", async () => {
  const conn = { permissions: ["manage"] } as Connection;
  const task = {
    id: 9,
    title: "Read",
    kind: "routine",
    is_recurring: true,
    routine: null,
    due_date: "2027-01-03T10:00:00Z",
  } as Task;
  vi.spyOn(api, "listTags").mockResolvedValue([]);
  const update = vi.spyOn(api, "updateTask").mockResolvedValue(task);
  render(<TaskForm conn={conn} task={task} onSaved={vi.fn()} onCancel={vi.fn()} />);
  await userEvent.type(screen.getByLabelText("Title"), " chapters");
  await userEvent.click(screen.getByRole("button", { name: "Save changes" }));
  expect(update).toHaveBeenCalledWith(conn, 9, { title: "Read chapters" }, expect.any(String));
});
