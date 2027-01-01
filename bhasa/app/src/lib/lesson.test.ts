import { expect, it } from "vitest";
import { checkCardLocally, normalizeAnswer } from "./lesson";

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
