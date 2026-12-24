import { expect, it } from "vitest";
import { readSession, type Session } from "./studioSession";

function example(): Session {
  return {
    tracks: Array(16).fill(null),
    project: {
      name: "Draft",
      bpm: 120,
      seed: 0,
      swing: 0,
      pads: Array.from({ length: 16 }, () => ({
        voice: { Sample: 6 },
        trim: [0, 1],
        gain: 1,
        pan: 0,
        attack: 0,
        release: 0,
        drive: 0,
        cutoff: 16000,
        delay: 0,
        reverb: 0,
        stretch: 1,
        reverse: false,
        normalize: false,
      })),
      patterns: [
        {
          steps: 16,
          hits: [
            {
              track: 0,
              step: 0,
              pad: 0,
              note: 60,
              velocity: 1,
              length: 1,
              offset: 0,
              probability: 1,
            },
          ],
        },
      ],
      arrangement: [0],
    },
  };
}
it("keeps an editable session even when the source is missing", () => {
  const s = example();
  expect(readSession(JSON.stringify(s))).toEqual(s);
});
it("rejects invalid references and fields before showing a session", () => {
  const cases: ((s: Session) => void)[] = [
    (s) => (s.project.patterns = []),
    (s) => (s.project.arrangement = [1]),
    (s) => s.tracks.pop(),
    (s) => (s.project.pads[0].voice = { Sample: 22 }),
    (s) => (s.project.pads[0].gain = NaN),
    (s) => (s.project.patterns[0].hits[0].pad = 16),
    (s) => (s.project.patterns[0].hits[0].step = 16),
    (s) => (s.project.patterns[0].hits[0].note = -1),
  ];
  for (const corrupt of cases) {
    const s = example();
    corrupt(s);
    expect(() => readSession(JSON.stringify(s))).toThrow();
  }
});
