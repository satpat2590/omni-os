/// <reference types="node" />
import { readFileSync } from "node:fs";
import { it, expect } from "vitest";
import {
  KIT,
  marker,
  onset,
  quantize,
  seed,
  setNote,
  stepSeconds,
  validScore,
} from "./score";
it("preserves other chord tones, simultaneous drums and undo snapshots", () => {
  const original = seed();
  const n = original.patterns[0][0];
  const s = setNote(original, 0, { ...n, len: 11 });
  expect(validScore(s)).toBe(true);
  expect(s.patterns[0].length).toBe(original.patterns[0].length);
  expect(original.patterns[0][0].len).toBe(5);
  const erased = setNote(s, 0, n, true);
  expect(erased.patterns[0].some((v) => marker(v) === marker(n))).toBe(false);
  expect(
    erased.patterns[0].filter((v) => v.lane === 0 && v.step === 0),
  ).toHaveLength(3);
  expect(
    erased.patterns[0].filter((v) => v.lane === KIT && v.step === 0),
  ).toHaveLength(2);
});
it("snaps to swung subdivisions and preserves bar lengths at both tempo limits", () => {
  for (const bpm of [70, 160])
    for (const swing of [0, 40]) {
      const s = { ...seed(), bpm, swing };
      for (let j = 0; j < 129; j++)
        expect(quantize(s, onset(s, j) / stepSeconds(s))).toBe(j);
      expect(onset(s, 128)).toBeCloseTo((8 * 240) / bpm);
      expect(quantize(s, 15.99)).toBe(16);
    }
});
it("rejects invalid saved instruments, clips, time and pitches", () => {
  const s = seed();
  expect(validScore(JSON.parse(JSON.stringify(s)))).toBe(true);
  for (const change of [
    { order: [4] },
    { order: [] },
    { order: Array(65).fill(0) },
    { patches: [0, 1, 2, 10] },
    { patches: [] },
    { bpm: 0 },
    { levels: [100] },
    { swing: 42 },
  ])
    expect(validScore({ ...s, ...change })).toBe(false);
  for (const change of [
    { lane: 7 },
    { key: 999 },
    { step: 16 },
    { len: 0 },
    { lane: KIT, key: 8 },
  ])
    expect(validScore(setNote(s, 0, { ...s.patterns[0][0], ...change }))).toBe(
      false,
    );
});
it("ships pitched and percussive samples with signal and finite tails", () => {
  const bytes = readFileSync("instruments/producer.pcm");
  const data = new Int16Array(bytes.buffer, bytes.byteOffset, bytes.length / 2);
  let offset = 0;
  for (let i = 0; i < 22; i++) {
    const length = (i < 14 ? 4 : 2) * 24000;
    const x = data.subarray(offset, offset + length);
    expect(x[0]).toBe(0);
    expect(x.at(-1)).toBe(0);
    expect(x.subarray(0, 6000).some((v) => Math.abs(v) > 1000)).toBe(true);
    offset += length;
  }
  expect(offset).toBe(data.length);
});
