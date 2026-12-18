export const parts = [
  {
    name: "Harp",
    color: "#d0f68c",
    labels: ["D3", "F3", "G3", "A3", "C4", "D4", "F4", "G4"],
    seconds: 2,
    gain: 0.56,
    pan: -0.21,
  },
  {
    name: "Tin whistle",
    color: "#8ce0db",
    labels: ["D5", "F5", "G5", "A5", "C6", "D6", "F6", "G6"],
    seconds: 1,
    gain: 0.19,
    pan: 0.18,
  },
  {
    name: "Hand drums",
    color: "#ffc691",
    labels: ["Low", "Frame", "Barrel", "Cymbal"],
    seconds: 1,
    gain: 0.5,
    pan: -0.08,
  },
  {
    name: "Thunder",
    color: "#ebaaae",
    labels: ["Center", "Body", "Edge", "Rim"],
    seconds: 2,
    gain: 0.45,
    pan: 0,
  },
  {
    name: "Shaker",
    color: "#c8b2ff",
    labels: ["Push", "Pull", "Tap", "Swirl"],
    seconds: 1,
    gain: 0.27,
    pan: 0.29,
  },
  {
    name: "Tambourine",
    color: "#ecd482",
    labels: ["Flick", "Rim", "Palm", "Roll"],
    seconds: 1,
    gain: 0.28,
    pan: -0.25,
  },
];
export type Loop = { bpm: number; rows: number[][]; muted: boolean[] };
export const starter = (): Loop => ({
  bpm: 116,
  muted: parts.map(() => false),
  rows: [
    [1, 0, 4, 6, 0, 5, 4, 0, 2, 0, 4, 0, 3, 0, 2, 0],
    [0, 0, 0, 0, 4, 0, 3, 2, 0, 0, 0, 0, 1, 0, 0, 0],
    [1, 0, 0, 3, 2, 0, 0, 0, 1, 0, 0, 3, 2, 0, 0, 4],
    [1, 0, 0, 0, 0, 0, 3, 0, 1, 0, 0, 0, 0, 0, 0, 0],
    [0, 1, 0, 2, 0, 1, 0, 2, 0, 1, 0, 2, 0, 1, 0, 2],
    [0, 0, 3, 0, 0, 0, 1, 0, 0, 0, 3, 0, 0, 0, 4, 0],
  ],
});
export function valid(x: Loop) {
  return (
    !!x &&
    Number.isInteger(x.bpm) &&
    x.bpm >= 70 &&
    x.bpm <= 160 &&
    Array.isArray(x.muted) &&
    x.muted.length === 6 &&
    x.muted.every((v) => typeof v === "boolean") &&
    Array.isArray(x.rows) &&
    x.rows.length === 6 &&
    x.rows.every(
      (r, i) =>
        Array.isArray(r) &&
        r.length === 16 &&
        r.every(
          (n) => Number.isInteger(n) && n >= 0 && n <= parts[i].labels.length,
        ),
    )
  );
}
export function put(loop: Loop, i: number, j: number, n: number) {
  const rows = loop.rows.slice();
  rows[i] = rows[i].slice();
  rows[i][j] = n;
  return { ...loop, rows };
}
export function nearest(step: number) {
  return ((Math.round(step) % 16) + 16) % 16;
}
export function unpack(bytes: Uint8Array) {
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  let offset = 0;
  const bank = parts.map((p) =>
    p.labels.map(() => {
      const data = new Float32Array(p.seconds * 24000);
      for (let j = 0; j < data.length; j++, offset += 2)
        data[j] = view.getInt16(offset, true) / 32768;
      return data;
    }),
  );
  if (offset !== bytes.length) throw Error("Unexpected instrument bank size");
  return bank;
}
