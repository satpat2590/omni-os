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
