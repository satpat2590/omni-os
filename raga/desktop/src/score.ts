export const sounds = [
  "Grand piano",
  "Prism synth",
  "Warm pad",
  "Sub bass",
  "Drum kit",
];
export const instruments = [
  ...sounds.slice(0, 4),
  "Harp",
  "Tin whistle",
  "Electric piano",
  "Drawbar organ",
  "Strings",
  "Marimba",
];
export const MAX_PATTERNS = 16,
  MAX_BARS = 64;
export const patch = (s: Score, lane: number) => s.patches?.[lane] ?? lane;
export const colors = ["#d0f68c", "#87ddd9", "#cbb0ff", "#ffd28c", "#ffab95"];
export const drums = [
  "Kick",
  "Snare",
  "Closed hat",
  "Open hat",
  "Clap",
  "Tom",
  "Crash",
  "Pedal hat",
];
export const names = [
  "C",
  "C♯",
  "D",
  "D♯",
  "E",
  "F",
  "F♯",
  "G",
  "G♯",
  "A",
  "A♯",
  "B",
];
export const pitch = (n: number) => names[n % 12] + (Math.floor(n / 12) - 1);
export const pianoKeys = "awsedftgyhujk",
  drumKeys = "zxcvbnm,";
export const KIT = 4;
export type Note = {
  lane: number;
  key: number;
  step: number;
  len: number;
  accent: boolean;
};
export type Score = {
  patches?: number[];
  bpm: number;
  swing: number;
  club: boolean;
  patterns: Note[][];
  order: number[];
  levels: number[];
  tone: number[];
  muted: boolean[];
};
export const marker = (n: Note) => n.lane + ":" + n.key + ":" + n.step;
export const barName = (n: number) => "ABCDEFGHIJKLMNOP"[n];
export const stepSeconds = (s: Score) => 15 / s.bpm;
export const onset = (s: Score, j: number) =>
  stepSeconds(s) * (j + (j % 2 ? s.swing / 100 : 0));
export function quantize(s: Score, steps: number) {
  const even = 2 * Math.floor(steps / 2),
    delta = steps - even,
    half = (1 + s.swing / 100) / 2;
  return even + (delta < half ? 0 : delta < 1 + half ? 1 : 2);
}
export function setNote(s: Score, bar: number, n: Note, erase = false) {
  const notes = s.patterns[bar].filter((old) => marker(old) !== marker(n));
  if (!erase) notes.push(n);
  return { ...s, patterns: s.patterns.map((p, i) => (i === bar ? notes : p)) };
}
export function seed(): Score {
  const patterns: Note[][] = [];
  for (let b = 0; b < 4; b++) {
    const notes: Note[] = [];
    function add(
      lane: number,
      key: number,
      step: number,
      len = 1,
      accent = false,
    ) {
      notes.push({ lane, key, step, len, accent });
    }
    const chord = [
      [60, 63, 67, 70],
      [60, 63, 65, 68],
      [60, 63, 67, 70],
      [62, 65, 67, 70],
    ][b];
    for (const n of chord) {
      add(0, n, 0, 5);
      add(0, n, 10, 3);
      if (b !== 0) add(2, n, 0, 14);
    }
    for (const t of [0, 7, 10]) add(3, [36, 32, 39, 34][b], t, t === 0 ? 5 : 2);
    for (const [i, t] of [3, 6, 9, 14].entries())
      add(1, chord[(i + b) % 4], t, 2);
    for (const t of b === 3 ? [0, 6, 10, 13] : [0, 4, 8, 12])
      add(KIT, 0, t, 1, true);
    for (const t of [4, 12]) {
      add(KIT, 1, t);
      if (b !== 0) add(KIT, 4, t);
    }
    for (let t = 0; t < 16; t += 2)
      add(KIT, t === 14 ? 3 : 2, t, 1, t % 4 === 2);
    if (b === 3) for (const t of [11, 14, 15]) add(KIT, 5, t);
    patterns.push(notes);
  }
  return {
    bpm: 112,
    swing: 10,
    club: true,
    patterns,
    order: [0, 1, 2, 3],
    tone: [50, 50, 50, 50],
    levels: [78, 50, 53, 76, 82],
    muted: sounds.map(() => false),
  };
}
export function validScore(s: Score) {
  const inRange = (n: number, min: number, max: number) =>
    Number.isInteger(n) && n >= min && n <= max;
  const lanes = (v: unknown[]) =>
    Array.isArray(v) && v.length === sounds.length;
  return (
    !!s &&
    inRange(s.bpm, 70, 160) &&
    inRange(s.swing, 0, 40) &&
    typeof s.club === "boolean" &&
    lanes(s.muted) &&
    s.muted.every((x) => typeof x === "boolean") &&
    Array.isArray(s.tone) &&
    s.tone.length === 4 &&
    s.tone.every((x) => inRange(x, 0, 100)) &&
    lanes(s.levels) &&
    s.levels.every((x) => inRange(x, 0, 100)) &&
    Array.isArray(s.order) &&
    s.order.length >= 1 &&
    s.order.length <= MAX_BARS &&
    (s.patches === undefined ||
      (Array.isArray(s.patches) &&
        s.patches.length === KIT &&
        s.patches.every((x) => inRange(x, 0, instruments.length - 1)))) &&
    Array.isArray(s.patterns) &&
    inRange(s.patterns.length, 4, MAX_PATTERNS) &&
    s.order.every((x) => inRange(x, 0, s.patterns.length - 1)) &&
    s.patterns.every(
      (p) =>
        Array.isArray(p) &&
        p.length <= 16 * (4 * 61 + 8) &&
        p.every(
          (n) =>
            n &&
            inRange(n.lane, 0, 4) &&
            inRange(n.step, 0, 15) &&
            inRange(n.len, 1, 16) &&
            typeof n.accent === "boolean" &&
            (n.lane === KIT ? inRange(n.key, 0, 7) : inRange(n.key, 24, 84)),
        ) &&
        new Set(p.map(marker)).size === p.length,
    )
  );
}

export function blank(): Score {
  return { ...seed(), patterns: [[], [], [], []], swing: 0 };
}
export function withPatch(s: Score, lane: number, value: number) {
  return {
    ...s,
    patches: Array.from({ length: KIT }, (_, i) =>
      i === lane ? value : patch(s, i),
    ),
  };
}
