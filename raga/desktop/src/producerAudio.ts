import { invoke } from "@tauri-apps/api/core";
import {
  KIT,
  patch,
  onset,
  quantize,
  stepSeconds,
  type Score,
  type Note,
} from "./score";
import url from "../instruments/producer.pcm?url";

import { unpack } from "./loopModel";
import bankUrl from "../instruments/ensemble.pcm?url";
let ensemble: Float32Array[][];
const roots = [36, 42, 48, 52, 56, 60, 64, 68, 72, 76, 80, 84, 90, 96];
let pcm: Int16Array;
export async function loadSounds() {
  if (pcm) return;
  const response = await fetch(url);
  const data = await response.arrayBuffer();
  if (!response.ok || data.byteLength !== 3456000)
    throw Error("Piano and drums could not load");
  const bank = await fetch(bankUrl);
  if (!bank.ok) throw Error("Harp and whistle could not load");
  ensemble = unpack(new Uint8Array(await bank.arrayBuffer()));
  pcm = new Int16Array(data);
}
function rack(ctx: BaseAudioContext, volume: number) {
  let offset = 0;
  const samples = Array.from({ length: roots.length + 8 }, (_, i) => {
    const count = (i < roots.length ? 4 : 2) * 24000;
    const buf = ctx.createBuffer(1, count, 24000),
      x = buf.getChannelData(0);
    for (let j = 0; j < count; j++) x[j] = pcm[offset++] / 32768;
    return buf;
  });
  const acoustic = ensemble.slice(0, 2).map((row) =>
    row.map((x) => {
      const buffer = ctx.createBuffer(1, x.length, 24000);
      buffer.getChannelData(0).set(x);
      return buffer;
    }),
  );
  const out = ctx.createGain(),
    compressor = ctx.createDynamicsCompressor();
  out.gain.value = volume;
  compressor.threshold.value = -12;
  compressor.ratio.value = 8;
  compressor.knee.value = 6;
  compressor.connect(out).connect(ctx.destination);
  const echo = ctx.createDelay(),
    feedback = ctx.createGain(),
    tone = ctx.createBiquadFilter();
  tone.frequency.value = 3400;
  echo.delayTime.value = 0.31;
  feedback.gain.value = 0.27;
  echo.connect(tone).connect(feedback).connect(echo);
  const echoPan = ctx.createStereoPanner();
  echoPan.pan.value = -0.42;
  feedback.connect(echoPan).connect(compressor);
  let hat: AudioBufferSourceNode | undefined;
  function trigger(s: Score, n: Note, t: number, held = false) {
    const { lane, key } = n;
    const level = (s.levels[lane] / 100) * (n.accent ? 1 : 0.68);
    const channel = ctx.createGain();
    channel.gain.value = level;
    const pan = ctx.createStereoPanner();
    pan.pan.value =
      lane === KIT
        ? [0, -0.09, 0.32, 0.32, -0.18, -0.24, 0.4, 0.31][key]
        : lane === 0
          ? Math.min(0.32, Math.max(-0.32, (key - 64) * 0.018))
          : [0, 0.2, -0.13, 0][lane];
    channel.connect(pan).connect(compressor);
    const end = t + stepSeconds(s) * n.len;
    if (lane === KIT) {
      const src = ctx.createBufferSource(),
        g = ctx.createGain();
      src.buffer = samples[roots.length + key];
      // Anchor the transient to the scheduled hit, including during offline rendering.
      g.gain.setValueAtTime(
        [0.72, 1, 0.65, 0.39, 0.85, 0.62, 0.26, 0.55][key],
        t,
      );
      src.playbackRate.value =
        [1.36, 1.03, 1.2, 1, 1, 0.75, 1, 1][key] * (s.club ? 1.07 : 1);
      src.connect(g).connect(channel);
      if (key === 2 || key === 3 || key === 7) {
        hat?.stop(t);
        hat = src;
      }
      if (s.club) {
        const filter = ctx.createBiquadFilter();
        filter.type = "highpass";
        filter.frequency.value = [130, 180, 5200, 4100, 600, 120, 1700, 3500][
          key
        ];
        g.disconnect();
        g.connect(filter).connect(channel);
        g.gain.exponentialRampToValueAtTime(
          0.0001,
          t + [0.26, 0.71, 0.24, 0.75, 0.46, 0.77, 1.7, 0.23][key],
        );
        if ([0, 1, 5].includes(key)) {
          const o = ctx.createOscillator(),
            env = ctx.createGain(),
            freq = key === 0 ? 49 : key === 1 ? 184 : 90;
          o.frequency.setValueAtTime(freq * (key === 0 ? 4 : 1.55), t);
          o.frequency.exponentialRampToValueAtTime(freq, t + 0.055);
          env.gain.setValueAtTime(key === 0 ? 0.66 : 0.39, t);
          env.gain.exponentialRampToValueAtTime(
            0.0001,
            t + (key === 1 ? 0.19 : 0.65),
          );
          o.connect(env).connect(channel);
          o.start(t);
          o.stop(t + 0.7);
        }
      }
      src.start(t);
      return () => {};
    }
    const env = ctx.createGain(),
      filter = ctx.createBiquadFilter();
    const sources: AudioScheduledSourceNode[] = [];
    const freq = 440 * 2 ** ((key - 69) / 12);
    const voice = patch(s, lane);
    const [attack, release, peak, sustain, brightness, tail] = [
      [0.003, 0.22, 0.49, 0.8, n.accent ? 12500 : 6500, 0],
      [0.008, 0.17, 0.17, 0.22, 4200, 630],
      [0.12, 0.5, 0.105, 0.8, 1250, 710],
      [0.008, 0.065, 0.29, 0.8, 460, 180],
      [0.003, 0.34, 0.6, 0.75, 8300, 0],
      [0.015, 0.13, 0.23, 0.85, 5400, 0],
      [0.004, 0.25, 0.33, 0.27, 6000, 1600],
      [0.014, 0.09, 0.23, 0.98, 5100, 0],
      [0.09, 0.42, 0.095, 0.86, 3200, 2450],
      [0.002, 0.12, 0.46, 0.002, 7000, 700],
    ][voice];
    env.gain.setValueAtTime(0.0001, t);
    env.gain.linearRampToValueAtTime(peak, t + attack);
    env.gain.setTargetAtTime(
      peak * sustain,
      t + attack,
      voice === 9 ? 0.09 : 0.14,
    );
    const cutoff = (hz: number) =>
      Math.min(ctx.sampleRate * 0.45, hz * 2 ** ((s.tone[lane] - 50) / 22));
    filter.frequency.setValueAtTime(cutoff(brightness), t);
    if (tail)
      filter.frequency.exponentialRampToValueAtTime(cutoff(tail), t + 0.33);
    filter.connect(env).connect(channel);
    if ([1, 2, 4, 8].includes(voice)) channel.connect(echo);
    if (voice === 0 || voice === 4 || voice === 5) {
      const keys =
        voice === 0
          ? roots
          : [50, 53, 55, 57, 60, 62, 65, 67].map(
              (v) => v + (voice === 5 ? 24 : 0),
            );
      const index = keys.reduce(
        (best, v, i) =>
          Math.abs(v - key) < Math.abs(keys[best] - key) ? i : best,
        0,
      );
      const src = ctx.createBufferSource();
      src.buffer = voice === 0 ? samples[index] : acoustic[voice - 4][index];
      src.playbackRate.value = 2 ** ((key - keys[index]) / 12);
      sources.push(src);
    } else if (voice === 6 || voice === 7 || voice === 9) {
      // Harmonic amplitudes for keyboard and mallet timbres.
      const partials =
        voice === 6
          ? [0, 1, 0.24, 0.06, 0.13]
          : voice === 7
            ? [0, 1, 0.7, 0.42, 0.31, 0, 0.16, 0, 0.08]
            : [0, 1, 0, 0, 0.44, 0, 0, 0, 0, 0.09];
      const osc = ctx.createOscillator();
      osc.setPeriodicWave(
        ctx.createPeriodicWave(
          new Float32Array(partials.length),
          Float32Array.from(partials),
        ),
      );
      osc.frequency.value = freq;
      sources.push(osc);
    } else {
      for (const cents of voice === 2
        ? [-9, 0, 9]
        : voice === 1
          ? [-5, 5]
          : voice === 8
            ? [-12, -3, 4, 12]
            : [0]) {
        const osc = ctx.createOscillator();
        osc.type = voice === 3 ? "triangle" : "sawtooth";
        osc.frequency.value = freq;
        osc.detune.value = cents;
        sources.push(osc);
      }
    }
    for (const source of sources) {
      source.connect(filter);
      source.start(t);
      source.stop(t + 8);
    }
    function off(at = ctx.currentTime) {
      const time = Math.max(t + attack, at);
      env.gain.setTargetAtTime(0.00001, time, release / 4);
      for (const src of sources) src.stop(time + release + 0.01);
    }
    if (!held) off(end);
    return off;
  }
  function tick(
    s: Score,
    bar: number,
    step: number,
    t: number,
    skip?: Set<string>,
  ) {
    for (const n of s.patterns[bar])
      if (
        n.step === step &&
        !s.muted[n.lane] &&
        !skip?.has(n.lane + ":" + n.key)
      )
        trigger(s, n, t);
  }
  return { trigger, tick, out };
}
export class Player {
  private ctx = new AudioContext({ latencyHint: "interactive" });
  private graph = rack(this.ctx, 1);
  private timer = 0;
  private origin = 0;
  private next = 0;
  private last = -1;
  private skip = new Set<string>();
  constructor(
    private read: () => Score,
    volume: number,
  ) {
    this.volume(volume);
  }
  volume(v: number) {
    this.graph.out.gain.setTargetAtTime(v, this.ctx.currentTime, 0.01);
  }
  resume() {
    return this.ctx.resume();
  }
  close() {
    clearInterval(this.timer);
    void this.ctx.close();
  }
  play(n: Note, held = false) {
    return this.graph.trigger(this.read(), n, this.ctx.currentTime, held);
  }
  clock() {
    return (this.ctx.currentTime - this.origin) / stepSeconds(this.read());
  }
  record(n: Note) {
    const j = quantize(this.read(), this.clock());
    if (j === this.next) this.skip.add(n.lane + ":" + n.key);
    return (j + 16) % 16;
  }
  start(
    order: number[],
    paint: (index: number, step: number) => void,
    finish?: () => void,
  ) {
    this.origin = this.ctx.currentTime + 0.04;
    const pump = () => {
      const s = this.read(),
        now = this.ctx.currentTime;
      if (
        (!finish || this.next < order.length * 16) &&
        now - this.origin - onset(s, this.next) > 0.2
      ) {
        this.next = Math.min(
          finish ? order.length * 16 : Infinity,
          Math.ceil(this.clock()),
        );
        this.skip.clear();
      }
      if (finish && now >= this.origin + songSeconds(s, order)) {
        clearInterval(this.timer);
        finish();
        return;
      }
      while (
        (!finish || this.next < order.length * 16) &&
        this.origin + onset(s, this.next) < now + 0.05
      ) {
        const slot = Math.floor(this.next / 16) % order.length;
        this.graph.tick(
          s,
          order[slot],
          this.next % 16,
          this.origin + onset(s, this.next),
          this.skip,
        );
        this.skip.clear();
        this.next++;
      }
      let j = this.next - 1;
      if (this.origin + onset(s, j) > now) j--;
      if (j >= 0 && j !== this.last) {
        this.last = j;
        paint(Math.floor(j / 16) % order.length, j % 16);
      }
    };
    pump();
    this.timer = window.setInterval(pump, 15);
  }
}
// Leave release time after the last event. A song starts from silence, a loop
// gets one warm-up pass so the seam includes the preceding bar's decay.
export function songSeconds(s: Score, order: number[]) {
  const last = order.at(-1)!;
  const end = s.patterns[last].reduce(
    (time, n) =>
      s.muted[n.lane]
        ? time
        : Math.max(time, onset(s, n.step) + n.len * stepSeconds(s)),
    0,
  );
  const bar = 16 * stepSeconds(s);
  return (order.length - 1) * bar + Math.max(bar, end + 1.5);
}
export async function exportScore(s: Score, order: number[], song = false) {
  const length = Math.round(
    44100 * (song ? songSeconds(s, order) : stepSeconds(s) * order.length * 16),
  );
  const offset = song ? 0 : length;
  const ctx = new OfflineAudioContext(2, length + offset, 44100),
    graph = rack(ctx, 1);
  for (let j = 0; j < order.length * (song ? 16 : 32); j++)
    graph.tick(
      s,
      order[Math.floor(j / 16) % order.length],
      j % 16,
      onset(s, j),
    );
  const rendered = await ctx.startRendering(),
    pcm = new Uint8Array(length * 4),
    data = new DataView(pcm.buffer);
  let peak = 0;
  for (let i = 0; i < 2; i++)
    for (const v of rendered.getChannelData(i).subarray(offset))
      peak = Math.max(peak, Math.abs(v));
  if (!peak) throw Error("Add notes or unmute a channel before saving.");
  for (let c = 0; c < 2; c++) {
    const a = rendered.getChannelData(c);
    for (let j = 0; j < length; j++)
      data.setInt16(
        4 * j + c * 2,
        Math.round((29000 * a[j + offset]) / peak),
        true,
      );
  }
  return invoke<string>("ensemble_save", pcm);
}
