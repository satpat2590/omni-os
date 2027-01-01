import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { Handwriting } from "./Handwriting";

afterEach(() => vi.unstubAllGlobals());
it.each(["hi", "ja"])("scales and submits completed strokes for %s", async (pack) => {
  const conn = {
    bridge: "https://host.example",
    connectionId: "one",
    credential: "test",
    name: "Device",
    permissions: ["confirm"],
    source: "bhasa" as const,
  };
  const fetcher = vi
    .fn()
    .mockResolvedValueOnce(
      Response.json({
        items: [
          {
            item_id: "test",
            kind: "script",
            payload: { glyph: pack === "ja" ? "し" : "अ", strokes: ["M0 0 L100 100"] },
          },
        ],
      }),
    )
    .mockResolvedValueOnce(
      Response.json({ results: [{ stroke_evaluation: { score: 100, correct: true, feedback: "Clean" } }] }),
    );
  vi.stubGlobal("fetch", fetcher);
  const onSaved = vi.fn();
  render(<Handwriting conn={conn} pack={pack} onSaved={onSaved} />);
  fireEvent.click(screen.getByText("Practice handwriting"));
  const canvas = await screen.findByRole("img");
  canvas.setPointerCapture = vi.fn();
  canvas.getBoundingClientRect = () => new DOMRect(10, 20, 200, 200);
  const start = { pointerId: 1, button: 0, clientX: 10, clientY: 20 };
  const end = { ...start, clientX: 210, clientY: 220 };
  fireEvent.pointerDown(canvas, start);
  fireEvent.pointerCancel(canvas, start);
  fireEvent.pointerUp(canvas, end);
  expect(screen.getByText("Check strokes")).toBeDisabled();
  fireEvent.pointerDown(canvas, start);
  fireEvent.pointerUp(canvas, end);
  fireEvent.click(screen.getByText("Undo"));
  expect(screen.getByText("Check strokes")).toBeDisabled();
  fireEvent.pointerDown(canvas, start);
  fireEvent.pointerUp(canvas, end);
  fireEvent.click(screen.getByText("Check strokes"));
  expect(await screen.findByText(/100\/100/)).toBeVisible();
  expect(JSON.parse(fetcher.mock.calls[1]?.[1].body)).toMatchObject({
    modality: "writing",
    pack_id: pack,
    attempts: [
      {
        user_strokes: [
          [
            [0, 0],
            [100, 100],
          ],
        ],
      },
    ],
  });
  expect(onSaved).toHaveBeenCalledOnce();
  fireEvent.click(screen.getByText("Clear"));
  fireEvent.click(screen.getByRole("button", { name: "Recall (hide guides)" }));
  fetcher.mockResolvedValueOnce(
    Response.json({
      results: [{ stroke_evaluation: { score: 40, correct: false, feedback: "Reversed stroke." } }],
    }),
  );
  fireEvent.pointerDown(canvas, end);
  fireEvent.pointerUp(canvas, start);
  fireEvent.click(screen.getByText("Check strokes"));
  expect(await screen.findByText(/Try again.*Reversed stroke/)).toBeVisible();
  expect(onSaved).toHaveBeenCalledTimes(2);
});

it("rejects off-target strokes in guided mode without advancing the stroke counter", async () => {
  const conn = {
    bridge: "https://host.example",
    connectionId: "one",
    credential: "test",
    name: "Device",
    permissions: ["confirm"],
    source: "bhasa" as const,
  };
  vi.stubGlobal(
    "fetch",
    vi.fn().mockResolvedValueOnce(
      Response.json({
        items: [
          {
            item_id: "kanji.matsu",
            kind: "script",
            payload: { glyph: "待", reading: "matsu", strokes: ["M 32 16 L 14 34", "M 34 36 L 12 62"] },
          },
        ],
      }),
    ),
  );

  render(<Handwriting conn={conn} pack="ja" onSaved={vi.fn()} />);
  fireEvent.click(screen.getByText("Practice handwriting"));
  const canvas = await screen.findByRole("img");
  canvas.setPointerCapture = vi.fn();
  canvas.getBoundingClientRect = () => new DOMRect(0, 0, 100, 100);

  // Off-target parallel stroke well below stroke 1 ("M 32 16 L 14 34")
  fireEvent.pointerDown(canvas, { pointerId: 1, button: 0, clientX: 32, clientY: 60 });
  fireEvent.pointerUp(canvas, { pointerId: 1, button: 0, clientX: 14, clientY: 78 });

  expect(screen.getByText(/0 of 2 strokes/)).toBeVisible();
  expect(screen.getByRole("status")).toHaveTextContent(/Off-target/i);
  expect(screen.getByText("Check strokes")).toBeDisabled();
});
