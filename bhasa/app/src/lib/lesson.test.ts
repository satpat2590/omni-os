import { afterEach, expect, it, vi } from "vitest";
import { checkCardLocally, getLesson, normalizeAnswer } from "./lesson";

it("normalizes NFKC width, case, whitespace, and punctuation", () => {
  expect(normalizeAnswer("  Good   Morning! ")).toBe("good morning");
  expect(normalizeAnswer("Ａａ。")).toBe("aa");
  expect(normalizeAnswer("नमस्ते।")).toBe("नमस्ते");
});

it("grades against accepted answers locally and marks missing keys as unverifiable", () => {
  const card = {
    item_id: "hira.a",
    kind: "script",
    reason: "new",
    item: { payload: { glyph: "あ", accepted: ["a", "あ"] } },
  };
  expect(checkCardLocally(card, " A ")).toEqual({ verifiable: true, correct: true, expected: "a" });
  expect(checkCardLocally(card, "ka")).toEqual({ verifiable: true, correct: false, expected: "a" });

  const noKey = {
    item_id: "vocab.water",
    kind: "vocab",
    reason: "new",
    item: { payload: { written: "水" } },
  };
  expect(checkCardLocally(noKey, "water")).toEqual({
    verifiable: false,
    correct: true,
    expected: "",
  });
});

afterEach(() => vi.unstubAllGlobals());

it("fills a unit the capped drill queue did not reach, in unit order", async () => {
  const conn = {
    bridge: "https://host.example",
    connectionId: "one",
    credential: "test",
    name: "Device",
    permissions: ["confirm" as const],
    source: "bhasa" as const,
  };
  const earlier = Array.from({ length: 50 }, (_, n) => ({
    item_id: `early.${n}`,
    kind: "vocab",
    reason: "due",
    item: { payload: { written: "あ" } },
  }));
  const bundle = {
    manifest: { morphology_rules: { verb: { forms: { polite: { label: "polite present" } } } } },
    items: [
      { item_id: "kata.a", kind: "script", payload: { glyph: "ア", accepted: ["a"] } },
      { item_id: "kata.i", kind: "script", payload: { glyph: "イ", accepted: ["i"] } },
      {
        item_id: "morph.nomu",
        kind: "morphology",
        payload: { lemma: "のむ", meaning: "to drink", paradigm: "verb", forms: ["polite"] },
      },
    ],
    // Already scheduled for later, so the lesson leaves it alone.
    fsrs_summary: {
      "kata.i": [{ modality: "practice", state: "review", due_at: "2999-01-01T00:00:00Z" }],
    },
  };
  vi.stubGlobal(
    "fetch",
    vi
      .fn()
      .mockResolvedValueOnce(Response.json({ queue: earlier }))
      .mockResolvedValueOnce(Response.json(bundle)),
  );

  const cards = await getLesson(conn, "ja", { itemIds: ["kata.a", "kata.i", "morph.nomu"] });

  expect(cards.map((c) => [c.item_id, c.reason])).toEqual([
    ["kata.a", "new"],
    ["morph.nomu", "new"],
  ]);
  expect(cards[1]?.drill_preview).toEqual({ form_id: "polite", prompt: "のむ (to drink) -> polite present" });
});
