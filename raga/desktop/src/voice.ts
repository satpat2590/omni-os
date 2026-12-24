import {
  MAX_BARS,
  MAX_PATTERNS,
  quantize,
  stepSeconds,
  type Note,
  type Score,
} from "./score";

export type Take = { notes: Note[][]; clipped: boolean };

// Input frames are 20 ms apart. Ignore isolated pitch flips and short breaths,
// then snap both ends to the same swung grid as keyboard recording.
export function transcribe(
  frames: number[],
  score: Score,
  lane: number,
  start: number,
): Take {
  const smooth = frames.map((n, i) =>
    i > 0 && frames[i - 1] === frames[i + 1] ? frames[i - 1] : n,
  );
  const runs: { key: number; from: number; to: number }[] = [];
  for (let i = 0; i < smooth.length;) {
    const key = smooth[i],
      from = i;
    while (i < smooth.length && smooth[i] === key) i++;
    if (!key || i - from < 3) continue;
    const last = runs.at(-1);
    if (last && last.key === key && from - last.to <= 2) last.to = i;
    else runs.push({ key, from, to: i });
  }
  const limit = 16 * Math.min(4, MAX_PATTERNS - start);
  const snap = (i: number) =>
    quantize(score, ((i - runs[0].from) * 0.02) / stepSeconds(score));
  const notes: Note[][] = [];
  let clipped = false;
  for (const [i, run] of runs.entries()) {
    const step = snap(run.from),
      next = runs[i + 1];
    const end = Math.min(
      next ? snap(next.from) : Infinity,
      Math.max(step + 1, snap(run.to)),
    );
    if (end > limit) clipped = true;
    for (let j = step; j < Math.min(limit, end);) {
      const bar = Math.floor(j / 16),
        len = Math.min(limit - j, end - j, 16 - (j % 16));
      while (notes.length <= bar) notes.push([]);
      notes[bar].push({ lane, key: run.key, step: j % 16, len, accent: false });
      j += len;
    }
  }
  return { notes, clipped };
}

export function applyTake(
  s: Score,
  take: Take,
  lane: number,
  start: number,
  replace: boolean,
): Score {
  const patterns = s.patterns.slice(),
    order = s.order.slice();
  take.notes.forEach((notes, i) => {
    const index = start + i;
    if (index >= patterns.length) {
      patterns.push([]);
      if (order.length < MAX_BARS) order.push(index);
    }
    const rest = patterns[index].filter(
      (n) =>
        n.lane !== lane ||
        (!replace && !notes.some((v) => v.key === n.key && v.step === n.step)),
    );
    patterns[index] = [...rest, ...notes];
  });
  return {
    ...s,
    patterns,
    order,
    muted: s.muted.map((v, i) => (i === lane ? false : v)),
  };
}
