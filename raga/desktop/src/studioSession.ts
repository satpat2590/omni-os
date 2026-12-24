export type Pad = {
  voice: string | { Sample: number };
  trim: [number, number];
  reverse: boolean;
  normalize: boolean;
  gain: number;
  pan: number;
  attack: number;
  release: number;
  drive: number;
  cutoff: number;
  delay: number;
  reverb: number;
  stretch: number;
};
export type Hit = {
  step: number;
  track: number;
  pad: number;
  note: number;
  length: number;
  offset: number;
  velocity: number;
  probability: number;
};
export type Pattern = { steps: number; hits: Hit[] };
export type Project = {
  name: string;
  bpm: number;
  swing: number;
  seed: number;
  pads: Pad[];
  patterns: Pattern[];
  arrangement: number[];
};
export type Session = { project: Project; tracks: (number | null)[] };

export const synth = ["Sine", "Triangle", "Saw", "Square"];
const index = (i: number, length: number) =>
  Number.isInteger(i) && i >= 0 && i < length;

// Validate saved references before the editor dereferences a pad, note or pattern.
// A missing file is recoverable in Lab and does not invalidate the project.
export function readSession(raw: string): Session {
  const session: Session = JSON.parse(raw);
  const { project: p, tracks } = session;
  if (
    !p ||
    typeof p.name !== "string" ||
    !Number.isInteger(p.seed) ||
    !Number.isInteger(p.bpm) ||
    !Number.isFinite(p.swing) ||
    !Array.isArray(tracks) ||
    tracks.length !== 16 ||
    !tracks.every((t) => t === null || Number.isSafeInteger(t)) ||
    !Array.isArray(p.pads) ||
    p.pads.length !== 16 ||
    !p.pads.every(
      (pad) =>
        (typeof pad.voice === "string"
          ? synth.includes(pad.voice)
          : index(pad.voice.Sample, 6 + tracks.length)) &&
        typeof pad.reverse === "boolean" &&
        typeof pad.normalize === "boolean" &&
        Array.isArray(pad.trim) &&
        pad.trim.length === 2 &&
        [
          ...pad.trim,
          pad.gain,
          pad.pan,
          pad.attack,
          pad.release,
          pad.drive,
          pad.cutoff,
          pad.delay,
          pad.reverb,
          pad.stretch,
        ].every(Number.isFinite),
    ) ||
    !Array.isArray(p.patterns) ||
    !p.patterns.every(
      (pattern) =>
        [16, 32, 64].includes(pattern.steps) &&
        Array.isArray(pattern.hits) &&
        pattern.hits.every(
          (h) =>
            index(h.step, pattern.steps) &&
            index(h.track, 8) &&
            index(h.pad, p.pads.length) &&
            index(h.note, 128) &&
            [h.length, h.offset, h.velocity, h.probability].every(
              Number.isFinite,
            ),
        ),
    ) ||
    !Array.isArray(p.arrangement) ||
    !p.arrangement.length ||
    !p.arrangement.every((i) => index(i, p.patterns.length))
  )
    throw Error("Invalid Studio session");
  return session;
}
