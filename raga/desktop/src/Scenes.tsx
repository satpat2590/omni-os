import { useEffect, useRef } from "react";
import { Ink } from "./Ink";
import {
  names,
  type Scene,
  usesAudio,
  driveStill,
  drivePulse,
} from "./sceneDrive";

export { names, type Scene };
export type Preset = {
  warm: boolean;
  speed: number;
  level: number;
  intensity: number;
  feedback: number;
};
export const defaults: Preset = {
  warm: false,
  speed: 1,
  level: 1,
  intensity: 1,
  feedback: 0.5,
};
type Props = Preset & {
  scene: Scene;
  bands: { current: number[] };
  trace: { current: number[] };
  playing: boolean;
  fallback: () => void;
};
const tau = Math.PI * 2;
const { sin, cos } = Math;
function noise(i: number) {
  const v = sin(i * 137.52 + 69) * 3917.21;
  return v - Math.floor(v);
}
export function Scenes(props: Props) {
  if (props.scene === "Liquid Ink") return <Ink {...props} />;
  return <Field key={props.scene} {...props} />;
}
function Field(props: Props) {
  const ref = useRef<HTMLCanvasElement>(null);
  const params = useRef(props);
  params.current = props;
  useEffect(() => {
    const canvas = ref.current!,
      g = canvas.getContext("2d", { alpha: false });
    if (!g) {
      params.current.fallback();
      return;
    }
    const motion = matchMedia("(prefers-reduced-motion: reduce)");
    let handle = 0,
      t = 1,
      last = 0,
      bass = 0,
      spark = 0,
      slow = 0,
      res = 1;
    const dot = (x: number, y: number, r: number) => {
      g.beginPath();
      g.arc(x, y, r, 0, tau);
      g.fill();
    };
    function frame(now: number) {
      handle = requestAnimationFrame(frame);
      const dt = now - last;
      if (document.hidden || dt < (res < 0.8 ? 32 : 15)) return;
      last = now;
      if (dt > 36 && dt < 120) {
        if (++slow > 14) {
          res = Math.max(0.6, res * 0.8);
          slow = 0;
        }
      } else slow = 0;
      const {
        scene,
        warm,
        level,
        playing,
        bands,
        trace,
        speed,
        feedback,
        intensity,
      } = params.current;
      const w = Math.max(1, Math.floor(canvas.clientWidth * res)),
        h = Math.max(1, Math.floor(canvas.clientHeight * res));
      const r = Math.min(w, h) * 0.45;
      const resized = w !== canvas.width || h !== canvas.height;
      if (resized) {
        canvas.width = w;
        canvas.height = h;
      }
      if (motion.matches) {
        bass = 0;
        spark = 0;
      }
      const audio = usesAudio(scene);
      const active = audio && playing && !motion.matches;
      const spectrum = active ? bands.current : [];
      const energy = (i: number) => Math.min(1, (spectrum[i] || 0) * level);
      bass +=
        ((active ? Math.max(0, ...spectrum.slice(0, 9)) * level : 0) - bass) *
        0.28;
      spark +=
        ((active ? Math.max(0, ...spectrum.slice(13)) * level : 0) - spark) *
        0.32;
      if (!motion.matches)
        t +=
          Math.min(dt, 50) *
          0.001 *
          speed *
          (audio ? (playing ? 1 : 0.3) : 1);
      const a = warm ? 32 : 161,
        b = warm ? 343 : 263;
      const ctx = g!;
      ctx.globalCompositeOperation = "source-over";
      ctx.globalAlpha = motion.matches || resized ? 1 : 1 - feedback * 0.94;
      ctx.fillStyle = "#0a0c11";
      ctx.fillRect(0, 0, w, h);
      ctx.globalAlpha = 1;
      ctx.save();
      ctx.translate(w * 0.5, h * 0.47);
      ctx.globalCompositeOperation = "lighter";
      const pigment = (v: number, l: number, alpha: number) =>
        "hsla(" + v + ",92%," + l + "%," + Math.min(1, alpha * intensity) + ")";
      if (scene === "Still Garden") {
        const still = driveStill(t, speed, bands.current, playing);
        ctx.rotate(still.phase * 0.2);
        for (let j = 0; j < still.petals; j++) {
          ctx.beginPath();
          for (let i = 0; i <= 180; i++) {
            const angle = (tau * i) / 180;
            const length =
              r *
              (0.18 +
                0.03 * j +
                0.12 * sin(angle * 6 + still.phase + j * 0.4));
            ctx.lineTo(length * cos(angle), length * sin(angle));
          }
          ctx.strokeStyle = pigment(
            a + ((b - a) * j) / still.petals,
            62,
            still.glow,
          );
          ctx.lineWidth = 1.2;
          ctx.stroke();
        }
      } else if (scene === "Pulse Lattice") {
        const pulse = drivePulse(bands.current, playing, level);
        for (let i = 0; i < pulse.particles; i++) {
          const bin = pulse.bins[i % 32];
          const d = Math.sqrt(noise(i)) * (1.05 + bin * 0.35);
          const theta =
            noise(i + 9) * tau + t * (0.08 + bin * 0.4) + pulse.energy;
          const x = r * d * cos(theta),
            y = r * d * sin(theta) * 0.72;
          const size = 0.4 + bin * 2.4 + pulse.energy * 1.2;
          ctx.fillStyle = pigment(
            i % 2 ? a : b,
            58 + bin * 18,
            0.08 + 0.4 * bin + 0.12 * pulse.energy,
          );
          dot(x, y, size);
        }
      } else if (scene === "Lotus") {
        ctx.rotate(t * 0.08);
        for (let j = 0; j < 42; j++) {
          ctx.beginPath();
          for (let i = 0; i <= 512; i++) {
            const angle = (tau * i) / 512;
            const petal = cos(angle * 8 + sin(t * 0.7 + j * 0.075) * 2.7);
            const length =
              r *
              (0.16 +
                0.006 * j +
                (0.5 + petal * 0.5) *
                  (0.39 + 0.06 * sin(j * 0.27 + t) + 0.1 * bass) +
                0.085 * cos(16 * angle - j * 0.08 + t));
            ctx.lineTo(length * cos(angle), length * sin(angle));
          }
          ctx.strokeStyle = pigment(
            a + ((b - a) * j) / 42,
            59,
            0.23 + spark * 0.17,
          );
          ctx.lineWidth = 1;
          ctx.stroke();
        }
      } else if (scene === "Nebula") {
        ctx.rotate(-0.35 + 0.13 * sin(t * 0.16));
        ctx.scale(1, 0.62);
        for (let i = 0; i < 2200; i++) {
          const d = Math.sqrt(noise(i)) * 1.32;
          const theta =
            ((i % 4) * tau) / 4 +
            4.1 * d +
            0.62 * noise(i + 13) +
            (t * 0.11) / (d + 0.28);
          const x = r * d * cos(theta),
            y = r * (d * sin(theta) + 0.24 * (noise(i + 41) - 0.5));
          const size = 0.5 + noise(3 * i) ** 8 * 2.3 + energy(i % 32) * 1.5;
          const tone = i % 2 ? a : b;
          ctx.fillStyle = pigment(tone, 65, 0.12 + 0.35 * noise(i + 21));
          dot(x, y, size);
          if (i % 7 === 0) {
            ctx.fillStyle = pigment(tone, 48, 0.014 + 0.016 * bass);
            dot(x, y, size * 10);
          }
        }
      } else if (scene === "Mycelium") {
        const branch = (
          x: number,
          y: number,
          theta: number,
          d: number,
          k: number,
        ) => {
          const length = r * (0.045 + d * 0.016) * (0.62 + noise(k) * 0.61);
          const turn = theta + 0.42 * sin(k * 53 + t * 0.42);
          const nx = x + cos(turn) * length,
            ny = y + sin(turn) * length;
          ctx.strokeStyle = pigment(
            a + ((b - a) * d) / 7,
            63,
            0.21 + 0.24 * noise(k),
          );
          ctx.lineWidth = 0.36 + d * 0.21;
          ctx.beginPath();
          ctx.moveTo(x, y);
          ctx.quadraticCurveTo(
            x + length * 0.6 * cos(theta),
            y + length * 0.6 * sin(theta),
            nx,
            ny,
          );
          ctx.stroke();
          if (d > 0) {
            branch(nx, ny, turn - 0.45, d - 1, k * 2);
            branch(nx, ny, turn + 0.48, d - 1, k * 2 + 1);
          } else {
            ctx.fillStyle = pigment(a, 73, 0.48);
            dot(nx, ny, 0.8 + spark * 2.7 * noise(k));
          }
        };
        ctx.rotate(0.025 * t);
        for (let i = 0; i < 14; i++)
          branch(0, 0, (i * tau) / 14 + 0.12 * bass, 6, 31 + i);
      } else if (scene === "Oscilloscope") {
        const samples = active ? trace.current : [];
        ctx.strokeStyle = pigment(a, 44, 0.14);
        ctx.lineWidth = 1;
        for (let x = -w; x < w; x += 36) {
          ctx.beginPath();
          ctx.moveTo(x, -h);
          ctx.lineTo(x, h);
          ctx.stroke();
        }
        for (let y = -h; y < h; y += 36) {
          ctx.beginPath();
          ctx.moveTo(-w, y);
          ctx.lineTo(w, y);
          ctx.stroke();
        }
        ctx.beginPath();
        for (let i = 0; i < 256; i++) {
          ctx.lineTo(
            w * (i / 255 - 0.5),
            -r *
              0.86 *
              (samples[Math.round((i * (2.1 - speed)) / 2)] || 0) *
              level,
          );
        }
        for (const width of [20, 7, 2]) {
          ctx.strokeStyle = pigment(a, 72, 1.7 / width);
          ctx.lineWidth = width;
          ctx.stroke();
        }
      } else {
        const unit = Math.max(9, Math.round(w / 70));
        ctx.font = unit + "px monospace";
        ctx.textAlign = "center";
        for (let c = 0; c < 32; c++) {
          const strength = energy(c),
            x = ((c - 15.5) * w) / 35;
          const rows = 1 + Math.round((strength * h * 0.56) / unit);
          for (let j = 0; j < rows; j++) {
            ctx.fillStyle = pigment(
              j / rows > 0.84 ? b : a,
              70,
              0.38 + (0.45 * j) / rows,
            );
            ctx.fillText(
              "░▒▓█"[
                Math.min(3, Math.floor(4 * noise(c + j + Math.floor(t * 5))))
              ],
              x,
              h * 0.245 - j * unit,
            );
          }
          ctx.fillStyle = pigment(a, 74, 0.48);
          ctx.fillText(
            c.toString(16).padStart(2, "0"),
            x,
            h * 0.245 + unit * 1.7,
          );
        }
      }
      ctx.restore();
    }
    handle = requestAnimationFrame(frame);
    return () => cancelAnimationFrame(handle);
  }, []);
  return (
    <canvas
      ref={ref}
      aria-label={
        usesAudio(props.scene)
          ? props.scene + " audio visualization"
          : props.scene + " visual art"
      }
    />
  );
}
