import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { Reader } from "./Reader";

afterEach(() => vi.unstubAllGlobals());
it.each([
  ["ja", "水", "。"],
  ["hi", "पानी", "।"],
])("reads and mines %s with keyboard access and durable review", async (pack, surface, stop) => {
  const conn = {
    bridge: "https://host.example",
    connectionId: "one",
    credential: "test",
    name: "Device",
    permissions: ["manage"],
    source: "bhasa" as const,
  };
  const user = userEvent.setup();
  const items = [
    {
      item_id: "p",
      kind: "passage",
      annotated: {
        title: "Story",
        translation: "Context",
        tokens: [
          { surface, reading: "r", gloss: "water", item_id: "v", show_gloss: false },
          { surface: stop, reading: stop },
          { surface: "next", reading: "a", gloss: "new", show_gloss: true },
        ],
      },
    },
  ];
  let rows: unknown[] = [];
  const fetcher = vi.fn(async (url: string, init: RequestInit) => {
    if (url.includes("/packs/")) return Response.json({ items });
    if (init.method === "POST") {
      const row = { ...JSON.parse(String(init.body)), id: 1 };
      rows = [row];
      return Response.json(row);
    }
    return Response.json({ items: rows });
  });
  vi.stubGlobal("fetch", fetcher);
  const ui = <Reader conn={conn} pack={pack} />;
  const view = render(ui);
  await user.click(screen.getByText("Read a passage"));
  const word = await screen.findByRole("button", { name: surface });
  expect(screen.queryByText(/water/)).toBeNull();
  expect(screen.getByText(/a new/)).toBeVisible();
  word.focus();
  await user.keyboard("{Enter}");
  expect(screen.getByText(/water/)).toBeVisible();
  const button = screen.getAllByText("Save sentence")[0] as HTMLElement;
  await user.dblClick(button);
  expect(fetcher.mock.calls.filter((c) => c[1].method === "POST")).toHaveLength(1);
  expect(rows).toMatchObject([{ sentence: surface + stop, source_ref: "p#1", target_item_id: "v" }]);
  view.unmount();
  render(<Reader conn={{ ...conn, connectionId: "two" }} pack={pack} />);
  await user.click(screen.getByText("Read a passage"));
  expect(await screen.findByText(surface + stop)).toBeVisible();
});

it("restores a pending sentence after reopening a cached passage offline", async () => {
  const { clearBhasaStorage } = await import("../lib/storage");
  await clearBhasaStorage();
  const conn = {
    bridge: "https://host.example",
    connectionId: "one",
    credential: "test",
    name: "Device",
    permissions: ["manage"],
    source: "bhasa" as const,
  };
  const user = userEvent.setup();
  const data = {
    items: [
      {
        item_id: "p",
        kind: "passage",
        annotated: {
          title: "Story",
          translation: "Water",
          tokens: [{ surface: "水", reading: "みず", gloss: "water", show_gloss: true }],
        },
      },
    ],
  };
  vi.stubGlobal(
    "fetch",
    vi
      .fn()
      .mockResolvedValueOnce(Response.json(data))
      .mockResolvedValueOnce(Response.json({ items: [] }))
      .mockRejectedValue(new Error("disconnected")),
  );
  const ui = <Reader conn={conn} pack="ja" backup={{ scope: "first", hash: "v1" }} />;
  const view = render(ui);
  await user.click(screen.getByText("Read a passage"));
  await user.click(await screen.findByText("Save sentence"));
  expect(await screen.findByText(/Saved on device/)).toBeVisible();
  view.unmount();
  render(ui);
  await user.click(screen.getByText("Read a passage"));
  expect(await screen.findByText("Review saved sentences")).toBeVisible();
  expect(screen.getByText("Saved")).toBeDisabled();
});

it("submits passage comprehension checks under modality=reading", async () => {
  const conn = {
    bridge: "https://host.example",
    connectionId: "one",
    credential: "test",
    name: "Device",
    permissions: ["confirm"],
    source: "bhasa" as const,
  };
  const user = userEvent.setup();
  const onSaved = vi.fn();
  const items = [
    {
      item_id: "passage.asagohan",
      kind: "passage",
      annotated: {
        title: "朝ごはん",
        translation: "In the morning I drink water.",
        tokens: [{ surface: "水", reading: "みず", gloss: "water", show_gloss: true }],
        questions: [{ prompt: "What does the speaker drink?", accepted: ["water"] }],
      },
    },
  ];
  const fetcher = vi.fn(async (url: string, init?: RequestInit) => {
    if (url.includes("/packs/")) return Response.json({ items });
    if (url.includes("/mined-sentences")) return Response.json({ items: [] });
    if (url.includes("/sessions") && init?.method === "POST") {
      return Response.json({
        correct_count: 1,
        results: [{ item_id: "passage.asagohan", correct: true, expected: "water" }],
      });
    }
    return Response.json({});
  });
  vi.stubGlobal("fetch", fetcher);

  render(<Reader conn={conn} pack="ja" dharmaTaskId={104} onSaved={onSaved} autoOpen />);
  const input = await screen.findByLabelText("What does the speaker drink?");
  await user.type(input, "water");
  await user.click(screen.getByRole("button", { name: "Check understanding" }));

  expect(await screen.findByText(/Reading check saved · 1 of 1 correct/)).toBeVisible();
  expect(onSaved).toHaveBeenCalledOnce();
  const postCall = fetcher.mock.calls.find((c) => String(c[0]).includes("/sessions"));
  expect(JSON.parse(String(postCall?.[1]?.body))).toMatchObject({
    pack_id: "ja",
    modality: "reading",
    dharma_task_id: 104,
    attempts: [{ item_id: "passage.asagohan", form_id: "0", response: "water" }],
  });
});

it("never displays Expected: null when a stale host returns expected: null", async () => {
  const conn = {
    bridge: "https://host.example",
    connectionId: "one",
    credential: "test",
    name: "Device",
    permissions: ["confirm"],
    source: "bhasa" as const,
  };
  const user = userEvent.setup();
  const items = [
    {
      item_id: "passage.asagohan",
      kind: "passage",
      annotated: {
        title: "朝ごはん",
        translation: "In the morning I drink water.",
        tokens: [{ surface: "水", reading: "みず", gloss: "water", show_gloss: true }],
        questions: [{ prompt: "What does the speaker drink?", accepted: ["water"] }],
      },
    },
  ];
  const fetcher = vi.fn(async (url: string, init?: RequestInit) => {
    if (url.includes("/packs/")) return Response.json({ items });
    if (url.includes("/mined-sentences")) return Response.json({ items: [] });
    if (url.includes("/sessions") && init?.method === "POST") {
      return Response.json({
        correct_count: 0,
        results: [{ item_id: "passage.asagohan", correct: false, expected: null }],
      });
    }
    return Response.json({});
  });
  vi.stubGlobal("fetch", fetcher);

  render(<Reader conn={conn} pack="ja" autoOpen />);
  const input = await screen.findByLabelText("What does the speaker drink?");
  await user.type(input, "water");
  await user.click(screen.getByRole("button", { name: "Check understanding" }));

  expect(await screen.findByText(/Checked locally \(1 of 1 correct\)/)).toBeVisible();
  expect(screen.queryByText(/Expected: null/)).toBeNull();
  expect(screen.getByText("Correct")).toBeVisible();
});
