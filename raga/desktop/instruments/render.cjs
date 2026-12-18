// Regenerate the offline bank from the six extracted Fantasy Ensemble CC0 packages.
// Run from the folder containing the *-SynthesisCore directories. Writes to stdout.
const path = require("node:path");
const rate = 24000;
const voices = [
  ["Harp", [50, 53, 55, 57, 60, 62, 65, 67], 2],
  ["Whistles", [74, 77, 79, 81, 84, 86, 89, 91], 1],
  ["Percussion", [36, 41, 53, 72], 1],
  ["ThunderDrums", [62, 64, 65, 67], 2],
  ["Shaker", [62, 64, 69, 71], 1],
  ["Tambourine", [60, 65, 66, 67], 1],
];
for (const [i, [name, notes, seconds]] of voices.entries()) {
  const file = name.replace("ThunderDrums", "thunder-drums").toLowerCase();
  const core = require(
    path.resolve(name + "-SynthesisCore", file + "-core.js"),
  );
  for (const note of notes) {
    const synth = i < 3 ? new core.Engine(rate) : new core.Instrument(rate);
    if (i === 1) {
      synth.setParam("type", 3);
      synth.setParam("breathSrc", 1);
      synth.setParam("floor", 0);
    }
    const left = new Float32Array(128),
      right = new Float32Array(128);
    if (i >= 4) for (let b = 0; b < 320; b++) synth.process(left, right, 128);
    const data = new Float32Array(rate * seconds);
    synth.noteOn(note, 0.78);
    for (let j = 0; j < data.length; j += 128) {
      if (j === 128 * 64) synth.noteOff(note);
      const n = Math.min(128, data.length - j);
      synth.process(left, right, n);
      for (let k = 0; k < n; k++) data[j + k] = (left[k] + right[k]) * 0.5;
    }
    const peak = data.reduce((a, v) => Math.max(a, Math.abs(v)), 0);
    if (!(peak > 0.001 && peak < 10)) throw Error(name + " " + note);
    const out = Buffer.alloc(data.length * 2);
    data.forEach((v, j) =>
      out.writeInt16LE(
        Math.round(
          ((29000 * v) / peak) *
            Math.min(1, j / 12, (data.length - 1 - j) / 1000),
        ),
        2 * j,
      ),
    );
    process.stdout.write(out);
  }
}
