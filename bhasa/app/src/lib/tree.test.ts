import { describe, expect, it } from "vitest";
import type { RoadmapUnitView } from "./roadmap";
import { mapUnitToSkillTarget } from "./tree";

type Unit = Pick<RoadmapUnitView, "level" | "skills" | "items">;

/** A unit of Japanese items, each given as `[kind, Soul Tree leaf]`. */
function unit(level: string, ...items: [kind: string, leaf: string][]): Unit {
  return {
    level,
    skills: [],
    items: items.map(([kind, leaf]) => ({
      item: { kind, soul_tree_node: `mental/languages/japanese/${leaf}` },
    })),
  } as unknown as Unit;
}

describe("mapUnitToSkillTarget for Japanese", () => {
  it.each([
    ["pure hiragana", unit("n5", ["script", "hiragana"]), "kana", "hiragana"],
    ["pure katakana", unit("n5", ["script", "katakana"]), "kana", "katakana"],
    ["kana with words", unit("n5", ["script", "hiragana"], ["vocab", "vocabulary"]), "kana", "hiragana"],
    ["pure kanji", unit("n5", ["script", "kanji"]), "n5", "kanji"],
    ["pure N4 kanji", unit("n4", ["script", "kanji"]), "n4", "kanji"],
    ["kanji with words", unit("n5", ["script", "kanji"], ["vocab", "vocabulary"]), "n5", "kanji"],
  ])("sends a %s unit to a level that asks its skill", (_name, input, examLevel, examSkill) => {
    expect(mapUnitToSkillTarget("ja", input)).toMatchObject({ examLevel, examSkill });
  });
});
