import { expect, it } from "vitest";
import { blank, validScore, withPatch, patch, seed } from "./score";
import { applyTake, transcribe } from "./voice";
const s = { ...blank(), bpm: 120 };
const hold = (key: number, n: number) => Array(n).fill(key);
it("trims silence, smooths pitch glitches and preserves rests between repeated notes", () => {
  const frames = [
    ...hold(0, 15),
    ...hold(57, 5),
    58,
    ...hold(57, 6),
    ...hold(0, 13),
    ...hold(57, 12),
  ];
  const { notes } = transcribe(frames, s, 1, 0);
  expect(notes[0].map((n) => [n.step, n.len, n.key])).toEqual([
    [0, 2, 57],
    [4, 2, 57],
  ]);
  expect(transcribe([0, 0, 57, 57, 0], s, 1, 0).notes).toEqual([]);
});
it("splits a hold over bars, limits the take and preserves the previous score", () => {
  const take = transcribe(hold(57, 425), s, 2, 3);
  expect(take.clipped).toBe(true);
  expect(take.notes.map((p) => p[0].len)).toEqual([16, 16, 16, 16]);
  const after = applyTake(s, take, 2, 3, false);
  expect(after.order).toEqual([0, 1, 2, 3, 4, 5, 6]);
  expect(validScore(after)).toBe(true);
  expect(s.patterns).toHaveLength(4);
  expect(transcribe(hold(57, 425), s, 2, 15).notes).toHaveLength(1);
});
it("replaces only the chosen channel and reads drafts from before patch selection", () => {
  const old = seed();
  expect(patch(old, 2)).toBe(2);
  const changed = withPatch(old, 2, 7);
  const take = transcribe(hold(57, 20), changed, 2, 1);
  const after = applyTake(changed, take, 2, 1, true);
  expect(validScore(after)).toBe(true);
  expect(after.patterns[1].filter((n) => n.lane === 2)).toEqual(take.notes[0]);
  expect(after.patterns[1].filter((n) => n.lane !== 2)).toEqual(
    old.patterns[1].filter((n) => n.lane !== 2),
  );
  expect(patch(after, 2)).toBe(7);
  expect(patch(old, 2)).toBe(2);
  expect(validScore({ ...after, order: Array(64).fill(1) })).toBe(true);
});
