import { expect, test } from "vitest";
import { clock, visible, nextId, type Library } from "./library";
const lib: Library = {
  folders: [],
  tracks: ["Wood", "Air", "Glass"].map((title, id) => ({
    id,
    title,
    artist: "Raga",
    album: "Study",
    format: "WAV",
    seconds: 12,
    rate: 44100,
    roots: id ? [1, 2] : [1],
    error: false,
  })),
};
test("one track per file across nested playlists", () => {
  expect(visible(lib, -1, "", [], "title").map((t) => t.title)).toEqual([
    "Air",
    "Glass",
    "Wood",
  ]);
  expect(visible(lib, 2, "", [], "default")).toHaveLength(2);
  expect(visible(lib, 1, " GLASS ", [], "default")).toEqual([lib.tracks[2]]);
  expect(visible(lib, -2, "study", [0], "default")).toEqual([lib.tracks[0]]);
});
test("playlist navigation wraps in both directions", () => {
  expect(nextId([], 0, 1)).toBeUndefined();
  expect(nextId([4, 2], 2, 1)).toBe(4);
  expect(nextId([4, 2], 4, -1)).toBe(2);
  expect(clock(124.9)).toBe("2:04");
});
