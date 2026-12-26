import { expect, test } from "vitest";
import {
  catalog,
  drivePulse,
  driveStill,
  names,
  PULSE_PARTICLES,
  usesAudio,
} from "./sceneDrive";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));

test("Still Garden is full-screen art with no audio input", () => {
  expect(usesAudio("Still Garden")).toBe(false);
  expect(catalog.find((s) => s.name === "Still Garden")).toEqual({
    name: "Still Garden",
    audio: false,
    weight: "light",
  });
  const quiet = driveStill(4, 1, [], false);
  const loud = driveStill(4, 1, [1, 1, 1, 1], true);
  expect(loud).toEqual(quiet);
  expect(quiet.petals).toBe(12);
});

test("Pulse Lattice is a heavy local audio-reactive scene", () => {
  expect(usesAudio("Pulse Lattice")).toBe(true);
  expect(catalog.find((s) => s.name === "Pulse Lattice")?.weight).toBe("heavy");
  const silent = drivePulse([], false, 1);
  const live = drivePulse(Array(32).fill(0.8), true, 1);
  expect(silent.particles).toBe(PULSE_PARTICLES);
  expect(live.particles).toBeGreaterThan(2000);
  expect(silent.energy).toBe(0);
  expect(live.energy).toBeGreaterThan(0.5);
});

test("scene catalog covers every Visualize name", () => {
  expect(catalog.map((s) => s.name)).toEqual([...names]);
});

test("Visualize modules stay independent of the Spotify handoff", () => {
  for (const file of ["sceneDrive.ts", "Scenes.tsx", "Ink.tsx"]) {
    const text = readFileSync(join(here, file), "utf8").toLowerCase();
    expect(text).not.toMatch(/spotify/);
    expect(text).not.toMatch(/ingest/);
    expect(text).not.toMatch(/plugin/);
    expect(text).not.toMatch(/raga_database/);
  }
});
