import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import type { Connection, Task, TreePath } from "../api/client";
import { HomePill, SecondHomeSwitch, taskCategories } from "./TaskHomes";

const conn: Connection = {
  bridge: "https://b.local",
  credential: "secret",
  connectionId: "c",
  name: "web",
  permissions: ["read", "manage"],
};
const mindful = { category: "mental", path: ["Mindfulness and Focus"] };
const yoga: TreePath = {
  tag_id: 12,
  category: "physical",
  path: ["Movement", "Yoga"],
  second_home: { ...mindful, linked: true },
};
const both = [yoga, { tag_id: 86, ...mindful }];

afterEach(() => vi.unstubAllGlobals());

it("names every category a task counts in, its own first", () => {
  expect(taskCategories({ category: "physical", soul_tree_paths: both })).toEqual(["physical", "mental"]);
  expect(taskCategories({ category: "social" })).toEqual(["social"]);
  expect(taskCategories({ category: null, soul_tree_paths: [] })).toEqual([]);
  render(<HomePill categories={["physical", "mental"]} detail=" · Yoga" />);
  expect(screen.getByText("Physical + Mental · Yoga")).toBeInTheDocument();
});

it("switches a task's second home off, and keeps one request id across a retry", async () => {
  const saved = { id: 5, title: "Yoga" } as Task;
  const fetchMock = vi
    .fn()
    .mockResolvedValueOnce(new Response(JSON.stringify({ error: "try again" }), { status: 500 }))
    .mockResolvedValueOnce(new Response(JSON.stringify(saved)));
  vi.stubGlobal("fetch", fetchMock);
  const onChanged = vi.fn();
  render(
    <SecondHomeSwitch
      conn={conn}
      task={{ id: 5, title: "Yoga", soul_tree_paths: both }}
      onChanged={onChanged}
    />,
  );
  const box = screen.getByRole("checkbox", { name: "Count Yoga as Mental too" });
  expect(box).toBeChecked();
  await userEvent.click(box);
  expect(await screen.findByRole("alert")).toBeInTheDocument();
  expect(box).toBeChecked(); // it shows what is saved, not what was asked
  await userEvent.click(box);
  await waitFor(() => expect(onChanged).toHaveBeenCalledWith(saved));
  const calls = fetchMock.mock.calls as unknown as [string, RequestInit][];
  const keys = calls.map(([, init]) => (init.headers as Record<string, string>)["Idempotency-Key"]);
  expect(keys[0]).toBe(keys[1]);
  expect(JSON.parse(String(calls[1]?.[1].body))).toEqual({ action: "set", tag_id: 12, second_home: false });
});

it("offers no switch for a node with one home", () => {
  const paths = [{ tag_id: 1, category: "physical", path: ["Strength"], second_home: null }];
  const { container } = render(
    <SecondHomeSwitch
      conn={conn}
      task={{ id: 1, title: "Lift", soul_tree_paths: paths }}
      onChanged={vi.fn()}
    />,
  );
  expect(container).toBeEmptyDOMElement();
});
