import { useEffect, useRef, useState, type CSSProperties } from "react";
import {
  Play,
  Square,
  Circle,
  Undo2,
  Download,
  Volume2,
  VolumeX,
  RotateCcw,
  Trash2,
} from "lucide-react";
import { parts, starter, put, valid, type Loop } from "./loopModel";
import { Session, loadBank, bounce } from "./ensembleAudio";
import "./ensemble.css";

const storage = "raga.ensemble.v1",
  keys = "asdghjkl";
const kit = [
  ["z", 3, 1, "Thunder"],
  ["x", 2, 2, "Frame"],
  ["c", 2, 3, "Barrel"],
  ["v", 4, 1, "Shaker"],
  ["b", 5, 3, "Tambourine"],
  ["n", 2, 4, "Cymbal"],
] as const;

export const ensembleShortcuts = {
  P: "Open Producer",
  Space: "Play or stop",
  R: "Record or finish take",
  "A S D G H J K L": "Play selected part",
  "Z X C V B N": "Play percussion",
  "↑ ↓": "Change instrument",
  "← →": "Move through steps",
  Enter: "Toggle focused step",
  "Shift + note": "Write and advance",
  M: "Mute selected part",
  "− / +": "Adjust tempo",
  "⌘ / Ctrl + Z": "Undo",
  "⌘ / Ctrl + S": "Save WAV",
  "1–8": "Workspaces",
  Esc: "Close help",
};

function restore(): Loop {
  try {
    const x = JSON.parse(localStorage.getItem(storage) ?? "null");
    if (valid(x)) return x;
  } catch {}
  return starter();
}
function tint(i: number) {
  return { "--ink": parts[i].color } as CSSProperties;
}
function Art({ part, k }: { part: number; k: number }) {
  return (
    <svg viewBox="0 0 100 108" aria-hidden="true" preserveAspectRatio="none">
      {part === 0 ? (
        <>
          {Array.from({ length: 7 }, (_, j) => (
            <path
              key={j}
              opacity={j === 3 ? 1 : 0.16}
              d={"M50 2 Q" + (50 + (j - 3) * (10 - k * 0.78)) + " 56 50 106"}
            />
          ))}
          <circle cx="50" cy={83 - k * 8} r="4" fill="currentColor" />
        </>
      ) : part === 1 ? (
        <>
          {Array.from({ length: 9 }, (_, j) => (
            <path
              key={j}
              opacity={0.24 + j * 0.07}
              d={"M0 54 Q25 " + (8 + j * 5) + " 50 54 T100 54"}
            />
          ))}
          <circle cx="50" cy="54" r={7 + k * 0.9} />
        </>
      ) : (
        <>
          {Array.from({ length: 8 }, (_, j) => (
            <ellipse
              key={j}
              cx="50"
              cy="54"
              rx={8 + j * 5}
              ry={8 + j * 5}
              opacity={0.9 - j * 0.09}
            />
          ))}
          <circle cx={50 + k * 7} cy="54" r="5" fill="currentColor" />
        </>
      )}
    </svg>
  );
}
export function Ensemble({
  volume,
  setVolume,
  showHelp,
  openProducer,
}: {
  showHelp: () => void;
  openProducer: () => void;
  volume: number;
  setVolume: (v: number) => void;
}) {
  const [loop, show] = useState(restore),
    [part, choose] = useState(0),
    [picked, select] = useState(parts.map(() => 1)),
    [ready, loaded] = useState(false),
    [playing, play] = useState(false),
    [recording, record] = useState(false),
    [step, cursor] = useState(-1),
    [flash, light] = useState(""),
    [notice, say] = useState(""),
    [busy, wait] = useState(false),
    [saved, status] = useState(true);
  const current = useRef(loop),
    group = useRef(""),
    history = useRef<Loop[]>([]),
    audio = useRef<Session | null>(null),
    timer = useRef(0),
    cells = useRef<(HTMLButtonElement | null)[]>([]),
    [column, point] = useState(0);
  const active = parts[part],
    note = picked[part];
  function stop() {
    audio.current?.close();
    audio.current = null;
    play(false);
    record(false);
    cursor(-1);
  }
  useEffect(() => {
    let open = true;
    loadBank()
      .then(() => {
        if (open) loaded(true);
      })
      .catch((e) => {
        if (open) say(String(e));
      });
    return () => {
      open = false;
      clearTimeout(timer.current);
      audio.current?.close();
      audio.current = null;
    };
  }, []);
  useEffect(() => {
    try {
      localStorage.setItem(storage, JSON.stringify(loop));
      status(true);
    } catch {
      status(false);
    }
  }, [loop]);
  useEffect(() => audio.current?.setVolume(volume), [volume]);
  function change(next: Loop, remember = true, kind = "") {
    if (remember && (!kind || group.current !== kind)) {
      history.current.push(current.current);
      if (history.current.length > 64) history.current.shift();
    }
    group.current = kind;
    current.current = next;
    show(next);
    say("");
  }
  function undo() {
    const before = history.current.pop();
    if (before) change(before, false);
  }
  function session() {
    if (!audio.current)
      audio.current = new Session(() => current.current, cursor, volume);
    const a = audio.current;
    void a.resume().catch((e) => {
      if (audio.current === a) {
        stop();
        say(String(e));
      }
    });
    return a;
  }
  function start() {
    try {
      session().start();
      play(true);
      say("");
      return true;
    } catch (e) {
      stop();
      say(String(e));
    }
  }
  function hear(i: number, n: number) {
    if (!ready) return;
    try {
      session().hit(i, n);
    } catch (e) {
      say(String(e));
      return;
    }
    clearTimeout(timer.current);
    light(i + "-" + n);
    timer.current = window.setTimeout(() => light(""), 185);
  }
  function move(i: number, j: number) {
    choose(i);
    cells.current[i * 16 + ((j + 16) % 16)]?.focus();
  }
  function toggleRecord() {
    if (!ready || (!playing && !start())) return;
    group.current = "";
    record(!recording);
  }
  function mute(i: number) {
    const before = current.current;
    change({
      ...before,
      muted: before.muted.map((m, k) => (k === i ? !m : m)),
    });
  }
  function strike(n: number, i = part, write = false) {
    if (!ready) return;
    select((xs) => xs.map((old, index) => (index === i ? n : old)));
    hear(i, n);
    const j = write
      ? column
      : recording
        ? audio.current?.position(i)
        : undefined;
    if (j !== undefined) {
      const next = put(current.current, i, j, n);
      next.muted = next.muted.map((v, index) => (index === i ? false : v));
      change(next, true, write ? "" : "take");
      if (write) move(i, j + 1);
    }
  }
  function edit(i: number, j: number) {
    point(j);
    choose(i);
    const n = current.current.rows[i][j] ? 0 : picked[i];
    change(put(current.current, i, j, n));
    if (n && !playing) hear(i, n);
  }
  useEffect(() => {
    function press(e: KeyboardEvent) {
      if (
        e.defaultPrevented ||
        e.isComposing ||
        e.altKey ||
        document.querySelector('[role="dialog"]')
      )
        return;
      const target = e.target;
      if (
        target instanceof HTMLElement &&
        (target.isContentEditable ||
          target.closest("textarea,select,input:not([type=range])"))
      )
        return;
      const k = e.key.toLowerCase();
      if (e.metaKey || e.ctrlKey) {
        if (!e.shiftKey && (k === "z" || k === "s")) {
          e.preventDefault();
          if (e.repeat) return;
          if (k === "z") undo();
          else if (ready && audible && !busy) void save();
        }
        return;
      }
      if (k.startsWith("arrow")) {
        if (target instanceof HTMLInputElement) return;
        e.preventDefault();
        const row = part + (k === "arrowup" ? -1 : k === "arrowdown" ? 1 : 0);
        move(
          (row + parts.length) % parts.length,
          column + (k === "arrowleft" ? -1 : k === "arrowright" ? 1 : 0),
        );
        return;
      }
      if (k === "-" || k === "=" || k === "+") {
        e.preventDefault();
        const before = current.current;
        const bpm = Math.min(
          160,
          Math.max(70, before.bpm + (k === "-" ? -1 : 1)),
        );
        if (bpm !== before.bpm) change({ ...before, bpm }, true, "tempo");
        return;
      }
      if (k === " ") {
        if (
          target instanceof HTMLButtonElement &&
          !target.closest(".ensemble,nav .active")
        )
          return;
        e.preventDefault();
        if (!e.repeat && ready) playing ? stop() : start();
        return;
      }
      if (
        k === "enter" &&
        e.repeat &&
        target instanceof Element &&
        target.closest(".enCell")
      )
        e.preventDefault();
      if (e.repeat || k.length !== 1) return;
      if (k === "?") {
        e.preventDefault();
        showHelp();
        return;
      }
      if (k === "r") {
        toggleRecord();
        return;
      }
      if (k === "m") {
        mute(part);
        return;
      }
      const idx = keys.indexOf(k);
      if (idx >= 0 && idx < active.labels.length)
        strike(idx + 1, part, e.shiftKey);
      const pad = kit.find(([key]) => key === k);
      if (pad) strike(pad[2], pad[1]);
    }
    window.addEventListener("keydown", press);
    return () => window.removeEventListener("keydown", press);
  });
  const audible = loop.rows.some(
    (row, i) => !loop.muted[i] && row.some(Boolean),
  );
  async function save() {
    wait(true);
    say("");
    try {
      say(await bounce(loop));
    } catch (e) {
      say(String(e));
    } finally {
      wait(false);
    }
  }
  const glow = step >= 0 && !loop.muted[part] ? loop.rows[part][step] : 0;
  return (
    <section className="ensemble" style={tint(part)}>
      <div className="enTop">
        <h1>Ensemble</h1>
        <button
          className="toProducer"
          title="P · Piano, synths and drum machine"
          onClick={openProducer}
        >
          Producer ↗
        </button>
        <button
          className="enPlay"
          aria-keyshortcuts="Space"
          disabled={!ready}
          onClick={playing ? stop : start}
        >
          {playing ? (
            <>
              <Square />
              Stop
            </>
          ) : (
            <>
              <Play />
              {ready ? "Play loop" : "Loading…"}
            </>
          )}
        </button>
        <button
          className="enRec"
          disabled={!ready}
          aria-pressed={recording}
          onClick={toggleRecord}
          aria-keyshortcuts="r"
        >
          <Circle />
          {recording ? "Finish take" : "Record"}
        </button>
        <label>
          <input
            type="range"
            aria-label="Tempo"
            min="70"
            max="160"
            value={loop.bpm}
            onChange={(e) =>
              change({ ...loop, bpm: +e.target.value }, true, "tempo")
            }
          />
          {loop.bpm} BPM
        </label>
        <button
          disabled={!history.current.length}
          onClick={undo}
          title="Undo last edit (⌘/Ctrl Z)"
        >
          <Undo2 />
          Undo
        </button>
        <button disabled={!audible || !ready || busy} onClick={save}>
          <Download />
          {busy ? "Rendering…" : "Save WAV"}
        </button>
      </div>
      <div className="enInstrument">
        <div className="enIntro">
          <small>
            {part < 2 ? "D MINOR PENTATONIC" : "PERCUSSION"}　/　0{part + 1}
          </small>
          <h2>{active.name}</h2>
          <p>
            {recording
              ? "Play a phrase. Each note lands on the nearest step. Finish take keeps the loop going."
              : part === 0
                ? "Sweep across the strings or try A · G · J · H. Press Record to keep your notes."
                : part === 1
                  ? "Play the keys over the harp. Every note fits the scale."
                  : "Tap a sound to try it. Press Record to layer a rhythm over the loop."}
          </p>
        </div>
        <div className="enPads" key={part}>
          {active.labels.map((label, k) => (
            <button
              key={k}
              aria-label={active.name + " " + label}
              disabled={!ready}
              aria-pressed={note === k + 1}
              className={
                flash === part + "-" + (k + 1) || glow === k + 1
                  ? "sounding"
                  : ""
              }
              onPointerDown={(e) => {
                if (e.button === 0) strike(k + 1);
              }}
              onPointerEnter={(e) => {
                if (
                  e.buttons === 1 &&
                  e.pointerType === "mouse" &&
                  e.relatedTarget instanceof Element &&
                  e.relatedTarget.closest(".enPads")
                )
                  strike(k + 1);
              }}
              onClick={(e) => {
                if (e.detail === 0) strike(k + 1);
              }}
            >
              <b>{label}</b>
              <Art part={part} k={k} />
              <kbd>{keys[k].toUpperCase()}</kbd>
            </button>
          ))}
        </div>
      </div>
      <div className="enKit" aria-label="Percussion keys" role="group">
        {kit.map(([key, i, n, name]) => (
          <button
            key={key}
            style={tint(i)}
            disabled={!ready}
            aria-label={"Play " + name}
            aria-keyshortcuts={key}
            className={flash === i + "-" + n ? "sounding" : ""}
            onClick={() => strike(n, i)}
          >
            <kbd>{key.toUpperCase()}</kbd>
            {name}
          </button>
        ))}
      </div>
      <div className="enGuide">
        <strong>{recording ? "● Recording" : "Two-bar loop"}</strong>
        <span>Space · play　 R · record　 ↑↓ · part　 ←→ · step</span>
        <button onClick={showHelp} aria-label="Ensemble shortcuts">
          ? Keys
        </button>
        <button onClick={() => change(starter())}>
          <RotateCcw />
          Starter
        </button>
        <button
          onClick={() =>
            change({
              ...loop,
              rows: loop.rows.map((r) => r.map(() => 0)),
              muted: parts.map(() => false),
            })
          }
        >
          <Trash2 />
          Clear
        </button>
      </div>
      <div className="enRow enBeats">
        <span />
        <span />
        {Array.from({ length: 16 }, (_, j) => (
          <span key={j} className={j === step ? "now" : ""}>
            {j % 2 ? "·" : 1 + ((j / 2) % 4)}
          </span>
        ))}
      </div>
      {parts.map((p, i) => (
        <div
          key={i}
          className={"enRow " + (i === part ? "chosen" : "")}
          style={tint(i)}
        >
          <button
            className="enMute"
            aria-label={(loop.muted[i] ? "Unmute " : "Mute ") + p.name}
            onClick={() => mute(i)}
          >
            {loop.muted[i] ? <VolumeX /> : <Volume2 />}
          </button>
          <button
            className="enName"
            aria-pressed={part === i}
            onClick={() => choose(i)}
          >
            {p.name}
          </button>
          {loop.rows[i].map((n, j) => (
            <button
              key={j}
              ref={(el) => {
                cells.current[i * 16 + j] = el;
              }}
              tabIndex={i === part && j === column ? 0 : -1}
              onFocus={() => {
                point(j);
                choose(i);
              }}
              aria-label={
                p.name + " step " + (j + 1) + (n ? " " + p.labels[n - 1] : "")
              }
              aria-pressed={!!n}
              className={
                "enCell " +
                (j === step ? "now " : "") +
                (loop.muted[i] ? "quiet" : "")
              }
              onClick={() => edit(i, j)}
            >
              {n ? i < 2 ? p.labels[n - 1] : <i /> : null}
            </button>
          ))}
        </div>
      ))}
      <div className="enFoot">
        <label>
          <Volume2 /> Volume{" "}
          <input
            type="range"
            min="0"
            max="1"
            step=".01"
            aria-label="Ensemble volume"
            value={volume}
            onChange={(e) => setVolume(+e.target.value)}
          />
        </label>
        <span>
          {saved ? "Draft saved on this device" : "Draft storage unavailable"}
        </span>
        <output role="status">
          {notice ||
            (!volume
              ? "Volume is muted."
              : !audible
                ? "Add a note or bring back the starter."
                : "")}
        </output>
      </div>
    </section>
  );
}
