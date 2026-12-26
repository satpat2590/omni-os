/** Pure Visualize drivers. Local canvas math only. */

export const names = [
  "Still Garden",
  "Pulse Lattice",
  "Liquid Ink",
  "Mycelium",
  "Nebula",
  "Oscilloscope",
  "Lotus",
  "Terminal",
] as const;
export type Scene = (typeof names)[number];

export type SceneSpec = {
  name: Scene;
  audio: boolean;
  weight: "light" | "standard" | "heavy";
};

export const catalog: SceneSpec[] = [
  { name: "Still Garden", audio: false, weight: "light" },
  { name: "Pulse Lattice", audio: true, weight: "heavy" },
  { name: "Liquid Ink", audio: true, weight: "standard" },
  { name: "Mycelium", audio: true, weight: "standard" },
  { name: "Nebula", audio: true, weight: "standard" },
  { name: "Oscilloscope", audio: true, weight: "standard" },
  { name: "Lotus", audio: true, weight: "standard" },
  { name: "Terminal", audio: true, weight: "standard" },
];

export function spec(scene: Scene): SceneSpec {
  return catalog.find((s) => s.name === scene) ?? catalog[0];
}

export function usesAudio(scene: Scene): boolean {
  return spec(scene).audio;
}

/** Generative art that ignores spectrum, waveform, and whether anything is playing. */
export function driveStill(
  t: number,
  speed: number,
  bands: readonly number[] = [],
  playing = false,
): { phase: number; petals: number; glow: number } {
  void bands;
  void playing;
  const phase = t * 0.15 * speed;
  return {
    phase,
    petals: 12,
    glow: 0.45 + 0.1 * Math.sin(phase),
  };
}

export const PULSE_PARTICLES = 3600;

/** Heavy local audio-reactive field. Silence (or paused) yields a quiet lattice. */
export function drivePulse(
  bands: readonly number[],
  playing: boolean,
  level: number,
): { energy: number; bins: number[]; particles: number } {
  const bins = Array.from({ length: 32 }, (_, i) =>
    playing ? Math.min(1, (bands[i] || 0) * level) : 0,
  );
  const energy = bins.reduce((a, b) => a + b, 0) / 32;
  return { energy, bins, particles: PULSE_PARTICLES };
}
