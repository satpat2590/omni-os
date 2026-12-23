import { invoke } from "@tauri-apps/api/core";
import { parts, unpack, type Loop, nearest } from "./loopModel";
import url from "../instruments/ensemble.pcm?url";

let bank: ReturnType<typeof unpack> | undefined;
export async function loadBank() {
  if (bank) return;
  const response = await fetch(url);
  if (!response.ok) throw Error("Cannot load the instruments");
  bank = unpack(new Uint8Array(await response.arrayBuffer()));
}
function player(ctx: BaseAudioContext, level: number) {
  if (!bank) throw Error("Sounds are still loading");
  const buffers = bank.map((row) =>
    row.map((data) => {
      const b = ctx.createBuffer(1, data.length, 24000);
      b.getChannelData(0).set(data);
      return b;
    }),
  );
  const master = ctx.createGain();
  master.gain.value = level;
  const limiter = ctx.createDynamicsCompressor();
  limiter.threshold.value = -9;
  limiter.ratio.value = 12;
  limiter.knee.value = 5;
  limiter.connect(master).connect(ctx.destination);
  const lanes = parts.map((part) => {
    const pan = ctx.createStereoPanner();
    pan.pan.value = part.pan;
    const gain = ctx.createGain();
    gain.gain.value = part.gain;
    gain.connect(pan).connect(limiter);
    return gain;
  });
  function hit(i: number, n: number, when = ctx.currentTime) {
    const src = ctx.createBufferSource();
    src.buffer = buffers[i][n - 1];
    src.connect(lanes[i]);
    src.start(when);
  }
  function tick(loop: Loop, j: number, time: number, skip?: Set<number>) {
    loop.rows.forEach((row, i) => {
      if (row[j] && !loop.muted[i] && !skip?.has(i)) hit(i, row[j], time);
    });
  }
  return { tick, hit, master };
}

// Schedule against the audio clock. Only paint the cursor when the sound is due.
export class Session {
  private ctx = new AudioContext({ latencyHint: "interactive" });
  private sound = player(this.ctx, 1);
  private timer = 0;
  private next = 0;
  private index = 0;
  private duration = 0;
  private last = -1;
  private monitored = new Set<number>();
  setVolume(level: number) {
    this.sound.master.gain.setTargetAtTime(level, this.ctx.currentTime, 0.01);
  }
  constructor(
    private read: () => Loop,
    private cursor: (j: number) => void,
    level: number,
  ) {
    this.sound.master.gain.value = level;
  }
  resume() {
    return this.ctx.resume();
  }
  hit(i: number, n: number) {
    this.sound.hit(i, n);
  }
  position(part: number) {
    // A live strike just ahead of the next step has already sounded.
    if (
      this.next - this.ctx.currentTime > 0 &&
      this.next - this.ctx.currentTime <= this.duration / 2
    )
      this.monitored.add(part);
    return nearest(
      this.index + (this.ctx.currentTime - this.next) / this.duration,
    );
  }
  start() {
    this.next = this.ctx.currentTime + 0.025;
    this.duration = 30 / this.read().bpm;
    const pump = () => {
      const now = this.ctx.currentTime;
      if (this.next < now - 0.1) {
        const skipped = Math.ceil((now - this.next) / this.duration);
        this.next += skipped * this.duration;
        this.index += skipped;
        this.monitored.clear();
      }
      while (this.next < now + 0.055) {
        const loop = this.read();
        this.sound.tick(loop, this.index % 16, this.next, this.monitored);
        this.monitored.clear();
        this.duration = 30 / loop.bpm;
        this.next += this.duration;
        this.index++;
      }
      const j = Math.floor(
        this.index + (now - this.next) / this.duration + 1e-6,
      );
      if (j >= 0 && j !== this.last) {
        this.last = j;
        this.cursor(j % 16);
      }
    };
    pump();
    this.timer = window.setInterval(pump, 15);
  }
  close() {
    clearInterval(this.timer);
    void this.ctx.close().catch(() => {});
  }
}
export async function bounce(loop: Loop) {
  const step = 30 / loop.bpm;
  // Preroll one cycle so ringing strings cross the exported loop boundary.
  const length = Math.round(step * 16 * 44100);
  const ctx = new OfflineAudioContext(2, length * 2, 44100),
    sound = player(ctx, 1);
  for (let j = 0; j < 32; j++) sound.tick(loop, j % 16, step * j);
  const audio = await ctx.startRendering();
  const pcm = new Uint8Array(length * 4),
    out = new DataView(pcm.buffer);
  let peak = 0;
  for (let c = 0; c < 2; c++)
    for (const v of audio.getChannelData(c).subarray(length))
      peak = Math.max(peak, Math.abs(v));
  if (!peak) throw Error("Add a note or unmute a part first");
  for (let c = 0; c < 2; c++) {
    const samples = audio.getChannelData(c);
    for (let i = 0; i < length; i++)
      out.setInt16(
        i * 4 + c * 2,
        Math.round((samples[length + i] * 29000) / peak),
        true,
      );
  }
  return invoke<string>("ensemble_save", pcm);
}
