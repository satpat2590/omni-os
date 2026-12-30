import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { StudyContext } from "./StudyContext";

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
