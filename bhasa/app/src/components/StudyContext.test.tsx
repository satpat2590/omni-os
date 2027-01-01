import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { DharmaGoalBar, partitionDharmaTasks, StudyContext } from "./StudyContext";

const conn = {
  bridge: "https://host.example",
  connectionId: "one",
  credential: "test",
  name: "Device",
  permissions: ["confirm"],
  source: "bhasa" as const,
};
const profile = {
  owner_id: "1",
  pack_id: null,
  known_item_ids: [],
  due_count: 0,
  exam_readiness_hint: [
    {
      pack_id: "ja",
      level: "n5",
      ready_for_atma_exam: true,
      note: "",
      total_items: 1,
      stable_items: 1,
      readiness_pct: 100,
    },
  ],
  active_pins: [{ pin_id: 1, pack_id: "ja", target_id: "water", reason: "reading" }],
  top_error_tags: [{ pack_id: "ja", tag: "word_order", count: 2 }],
};
afterEach(() => vi.unstubAllGlobals());
it("links a matching exam and refreshes upon return without starting it", async () => {
  const refresh = vi.fn();
  const fetcher = vi
    .fn()
    .mockResolvedValueOnce(Response.json([{ id: "japanese", language: "ja", levels: [{ id: "n5" }] }]))
    .mockResolvedValueOnce(
      Response.json([{ id: "japanese", language: "ja", levels: [{ id: "n5", latest: { passed: true } }] }]),
    );
  vi.stubGlobal("fetch", fetcher);
  render(<StudyContext conn={conn} pack="ja" profile={profile} refresh={refresh} />);
  expect(await screen.findByRole("link")).toHaveAttribute(
    "href",
    "https://host.example/app/#/exams?exam=japanese&level=n5",
  );
  expect(screen.getByText(/Pinned · water/)).toBeVisible();
  expect(screen.getByText(/word order/)).toBeVisible();
  fireEvent.focus(window);
  expect(await screen.findByText(/Latest exam · Passed/)).toBeVisible();
  expect(refresh).toHaveBeenCalledOnce();
  expect(fetcher.mock.calls.every((c) => c[1].method === "GET")).toBe(true);
});
it("handles unavailable Atma", async () => {
  vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new Error()));
  render(<StudyContext conn={conn} pack="ja" profile={profile} refresh={vi.fn()} />);
  expect(await screen.findByText(/exams unavailable/)).toBeVisible();
});

it("matches real GET /api/tasks classification payloads and supports creating a new Dharma goal", async () => {
  const user = userEvent.setup();
  const tasks = [
    {
      id: 10,
      title: "Read Japanese stories",
      is_active: true,
      kind: "task",
      classification: { node_id: "mental/languages/japanese/reading", path: ["Languages", "Japanese"] },
    },
    {
      id: 20,
      title: "General habit",
      is_active: true,
      kind: "routine",
      classification: { node_id: "physical/movement", path: ["Movement"] },
    },
    {
      id: 30,
      title: "Buy groceries",
      is_active: true,
      kind: "errand",
    },
  ];
  const partitioned = partitionDharmaTasks(tasks, "ja");
  expect(partitioned.languageTasks.map((t) => t.id)).toEqual([10]);
  expect(partitioned.otherTasks.map((t) => t.id)).toEqual([20]);

  const onSelect = vi.fn();
  const manageConn = { ...conn, permissions: ["read", "manage", "confirm"] };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (_url: string, init?: RequestInit) => {
      if (init?.method === "POST") {
        const body = JSON.parse(String(init.body));
        return new Response(JSON.stringify({ id: 55, title: body.title, is_active: true, kind: "routine" }), {
          status: 201,
        });
      }
      return Response.json(tasks);
    }),
  );

  render(<DharmaGoalBar conn={manageConn} pack="ja" selectedTaskId={undefined} onSelectTask={onSelect} />);
  expect(await screen.findByLabelText("Linked Dharma task")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: /new japanese goal/i }));
  await user.click(screen.getByRole("button", { name: /create & link/i }));
  expect(onSelect).toHaveBeenCalledWith(55, "Practice Japanese 3x a week");
});
