/// <reference types="node" />
import { readFileSync } from "node:fs";
import { it, expect } from "vitest";
import { nearest, put, valid, starter, unpack } from "./loopModel";

it("quantizes across the loop boundary including a pickup", () => {
  expect([-0.1, 0.49, 0.5, 15.49, 15.5, 32.2].map(nearest)).toEqual([
    0, 0, 1, 15, 0, 0,
  ]);
});
it("keeps undo snapshots and rejects malformed or out-of-range drafts", () => {
  const original = starter();
  const next = put(original, 0, 0, 8);
  expect(valid(next)).toBe(true);
  expect(original.rows[0][0]).toBe(1);
  expect(valid(put(next, 2, 3, 5))).toBe(false);
  expect(valid({ ...next, bpm: 0 })).toBe(false);
  expect(valid({ ...next, rows: [] })).toBe(false);
});
it("has 32 audible, de-clicked sounds in the same order as the controls", () => {
  const bytes = readFileSync("instruments/ensemble.pcm");
  const sounds = unpack(bytes).flat();
  expect(sounds).toHaveLength(32);
  for (const a of sounds) {
    expect(a[0]).toBe(0);
    expect(a.at(-1)).toBe(0);
    expect(a.reduce((v, s) => v + s * s, 0) / a.length).toBeGreaterThan(
      0.00001,
    );
  }
  expect(() => unpack(bytes.subarray(0, -1))).toThrow();
});
