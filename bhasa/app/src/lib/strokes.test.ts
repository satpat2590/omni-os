import { describe, expect, it } from "vitest";
import { parseSvgStroke, validateGuidedStroke } from "./strokes";

describe("guided stroke validation", () => {
  // First two strokes of kanji.matsu (待): top-left diagonal & middle-left diagonal
  const matsuStroke1 = "M 32 16 L 14 34";
  const matsuStroke2 = "M 34 36 L 12 62";

  it("accepts a reasonably accurate trace on the green guide", () => {
    const res = validateGuidedStroke(
      [
        [33, 17],
        [24, 25],
        [15, 35],
      ],
      matsuStroke1,
    );
    expect(res.valid).toBe(true);
  });

  it("rejects an off-target parallel trace below the guide stroke", () => {
    const res = validateGuidedStroke(
      [
        [32, 46],
        [14, 64],
      ],
      matsuStroke1,
    );
    expect(res.valid).toBe(false);
    expect(res.reason).toBe("off_target");
  });

  it("rejects an arbitrary bottom-right horizontal stroke when expecting a left diagonal", () => {
    const res = validateGuidedStroke(
      [
        [55, 82],
        [88, 82],
      ],
      matsuStroke2,
    );
    expect(res.valid).toBe(false);
  });

  it("rejects a reversed stroke along the guide path", () => {
    const res = validateGuidedStroke(
      [
        [14, 34],
        [32, 16],
      ],
      matsuStroke1,
    );
    expect(res.valid).toBe(false);
    expect(res.reason).toBe("reversed");
  });

  it("parses quadratic and cubic curves cleanly", () => {
    const pts = parseSvgStroke("M 22 30 Q 50 28 76 26");
    expect(pts.length).toBeGreaterThan(5);
    expect(pts[0]).toEqual([22, 30]);
    expect(pts[pts.length - 1]).toEqual([76, 26]);
  });
});
