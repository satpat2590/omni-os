export type Track = {
  id: number;
  title: string;
  artist: string;
  album: string;
  format: string;
  seconds: number;
  rate: number;
  roots: number[];
  error: boolean;
};
export type Library = {
  tracks: Track[];
  folders: { id: number; name: string; online: boolean }[];
};
export type Status = {
  id: number;
  position: number;
  paused: boolean;
  ended: boolean;
  failed: boolean;
  bands: number[];
  trace: number[];
};
export function visible(
  lib: Library,
  folder: number,
  query: string,
  favorites: number[],
  sort: string,
) {
  const q = query.toLowerCase().trim();
  const tracks = lib.tracks.filter(
    (t) =>
      (folder === -1 ||
        (folder === -2
          ? favorites.includes(t.id)
          : t.roots.includes(folder))) &&
      [t.artist, t.album, t.title].join(" ").toLowerCase().includes(q),
  );
  if (sort === "title" || sort === "artist")
    tracks.sort((a, b) => a[sort].localeCompare(b[sort]));
  return tracks;
}
export const clock = (s: number) =>
  Math.floor(s / 60) + ":" + String(Math.floor(s % 60)).padStart(2, "0");
export function nextId(ids: number[], current: number, offset: number) {
  const i = ids.indexOf(current);
  return ids.length
    ? ids[i < 0 ? 0 : (i + offset + ids.length) % ids.length]
    : undefined;
}
