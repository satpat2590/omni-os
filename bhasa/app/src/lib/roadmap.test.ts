import { describe, expect, it } from "vitest";
import { buildLanguageRoadmap, describeLanguage } from "./roadmap";

describe("Language catalog & roadmap builder", () => {
  it("cleans legacy Starter Pack titles into human language names and native scripts", () => {
    const ja = describeLanguage({ pack_id: "ja", locale: "ja", title: "Japanese Starter Pack" });
    expect(ja.name).toBe("Japanese");
    expect(ja.nativeName).toBe("日本語");

    const hi = describeLanguage({ pack_id: "hi", locale: "hi", title: "Hindi Starter Pack" });
    expect(hi.name).toBe("Hindi");
    expect(hi.nativeName).toBe("हिन्दी");

    const es = describeLanguage({ pack_id: "es", locale: "es", title: "Spanish Starter Pack" });
    expect(es.name).toBe("Spanish");
    expect(es.nativeName).toBe("Español");
  });

  it("computes stage/unit progress and marks the first unfinished unit as current", () => {
    const nowMs = Date.parse("2027-01-10T12:00:00Z");
    const roadmap = buildLanguageRoadmap(
      {
        pack_id: "ja",
        locale: "ja",
        version: "1.2.0",
        title: "Japanese",
        content_hash: "sha256:1",
        known_item_ids: ["hira.a", "hira.i"],
        fsrs_summary: {
          "vocab.mizu": [
            {
              modality: "practice",
              state: "review",
              reps: 2,
              lapses: 0,
              stability: 3.5,
              difficulty: 5,
              due_at: "2027-01-09T12:00:00Z",
            },
          ],
        },
        manifest: {
          levels: ["n5"],
          roadmap: [
            {
              stage_id: "s1",
              level: "n5",
              title: "Stage 1 · Foundations",
              units: [
                {
                  unit_id: "u1",
                  title: "Unit 1 · Vowels",
                  item_ids: ["hira.a", "hira.i"],
                },
                {
                  unit_id: "u2",
                  title: "Unit 2 · Words",
                  item_ids: ["vocab.mizu", "vocab.gakkou"],
                },
              ],
            },
          ],
        },
        items: [
          {
            item_id: "hira.a",
            kind: "script",
            level: "n5",
            payload: { glyph: "あ", reading: "a", accepted: ["a"], strokes: ["M 10 10 L 50 50"] },
          },
          {
            item_id: "hira.i",
            kind: "script",
            level: "n5",
            payload: { glyph: "い", reading: "i", accepted: ["i"], strokes: ["M 10 10 L 50 50"] },
          },
          {
            item_id: "vocab.mizu",
            kind: "vocab",
            level: "n5",
            payload: { written: "水", reading: "みず", meaning: "water", accepted: ["water"] },
          },
          {
            item_id: "vocab.gakkou",
            kind: "vocab",
            level: "n5",
            payload: { written: "学校", reading: "がっこう", meaning: "school", accepted: ["school"] },
          },
        ],
      },
      nowMs,
    );

    expect(roadmap.totalCount).toBe(4);
    expect(roadmap.stabilizedCount).toBe(2);
    expect(roadmap.dueCount).toBe(1);
    expect(roadmap.stages[0]?.units[0]?.status).toBe("completed");
    expect(roadmap.stages[0]?.units[1]?.status).toBe("current");
    expect(roadmap.nextUnit?.unitId).toBe("u2");
    expect(roadmap.stages[0]?.units[1]?.items.map((i) => i.state)).toEqual(["due", "new"]);
  });

  it("auto-synthesizes a structured roadmap for any future language without an explicit roadmap block", () => {
    const roadmap = buildLanguageRoadmap({
      pack_id: "ko",
      locale: "ko",
      version: "1.0.0",
      title: "Korean Starter Pack",
      content_hash: "sha256:ko",
      manifest: { levels: ["a1"] },
      items: [
        {
          item_id: "hangul.ga",
          kind: "script",
          level: "a1",
          payload: { glyph: "가", reading: "ga", accepted: ["ga"], strokes: ["M 10 10 L 40 40"] },
        },
        {
          item_id: "vocab.mul",
          kind: "vocab",
          level: "a1",
          payload: { written: "물", reading: "mul", meaning: "water", accepted: ["water"] },
        },
      ],
    });

    expect(roadmap.language.name).toBe("Korean");
    expect(roadmap.language.nativeName).toBe("한국어");
    expect(roadmap.stages).toHaveLength(1);
    expect(roadmap.stages[0]?.units.length).toBeGreaterThanOrEqual(2);
  });

  it("marks Day-1 reviewed units as completed and advances nextUnit even before 7-day stability", () => {
    const nowMs = Date.parse("2027-01-01T12:00:00Z");
    const roadmap = buildLanguageRoadmap(
      {
        pack_id: "ja",
        locale: "ja",
        version: "1.1.0",
        title: "Japanese",
        content_hash: "sha256:1",
        known_item_ids: [],
        fsrs_summary: {
          "hira.a": [
            {
              modality: "practice",
              state: "review",
              reps: 1,
              lapses: 0,
              stability: 3.17,
              difficulty: 5,
              due_at: "2027-01-04T12:00:00Z",
            },
          ],
          "hira.i": [
            {
              modality: "practice",
              state: "review",
              reps: 1,
              lapses: 0,
              stability: 3.17,
              difficulty: 5,
              due_at: "2027-01-04T12:00:00Z",
            },
          ],
        },
        manifest: {
          levels: ["n5"],
          roadmap: [
            {
              stage_id: "s1",
              level: "n5",
              title: "Stage 1",
              units: [
                { unit_id: "u1", title: "Unit 1 · Vowels", item_ids: ["hira.a", "hira.i"] },
                { unit_id: "u2", title: "Unit 2 · Words", item_ids: ["vocab.mizu"] },
              ],
            },
          ],
        },
        items: [
          {
            item_id: "hira.a",
            kind: "script",
            level: "n5",
            payload: { glyph: "あ", reading: "a", accepted: ["a"] },
          },
          {
            item_id: "hira.i",
            kind: "script",
            level: "n5",
            payload: { glyph: "い", reading: "i", accepted: ["i"] },
          },
          {
            item_id: "vocab.mizu",
            kind: "vocab",
            level: "n5",
            payload: { written: "水", reading: "みず", meaning: "water", accepted: ["water"] },
          },
        ],
      },
      nowMs,
    );

    expect(roadmap.stabilizedCount).toBe(0);
    expect(roadmap.learnedCount).toBe(2);
    expect(roadmap.stages[0]?.units[0]?.status).toBe("completed");
    expect(roadmap.stages[0]?.units[0]?.pct).toBe(100);
    expect(roadmap.stages[0]?.units[1]?.status).toBe("current");
    expect(roadmap.nextUnit?.unitId).toBe("u2");
  });
});
