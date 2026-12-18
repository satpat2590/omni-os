import { useEffect, useRef, useState } from "react";
import { invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import { clock, type Track } from "./library";
import "./perform.css";
import { Bridge } from "./Bridge";
const initial = `kick  X...x...X...x...
hat   ..x...xo..x...xo
clap  ....x.......x...
glass ...o..x..o...x.. 67
bass  X......x..x..... 36`;
type Props = { tracks: Track[]; volume: number };
type DeckState = [number, boolean, boolean, boolean];
const names = ["Kick", "Clap", "Hat", "Glass", "Rim", "Rain"];
export function Perform(props: Props) {
  const [mode, choose] = useState(0);
  const [crate, queue] = useState<number[]>([]),
    [bpm, tempo] = useState(122),
    [code, write] = useState(
      () => localStorage.getItem("raga.live") ?? initial,
    );
  return (
    <section className="perform">
      <div className="perfTop engines">
        <h1>Perform</h1>
        {["Raga Native", "djay MIDI", "VirtualDJ", "Live Studio"].map(
          (title, i) => (
            <button
              key={title}
              aria-pressed={mode === i}
              onClick={() => choose(i)}
            >
              {title}
            </button>
          ),
        )}
      </div>
      <p className="modeHint">
        Switching to an external controller stops local decks and loops.
        Disconnecting leaves external playback running.
      </p>
      {mode === 1 || mode === 2 ? (
        <Bridge key={mode} midi={mode === 1} />
      ) : (
        <LocalRig
          {...props}
          {...{ crate, queue, bpm, tempo, code, write }}
          studio={mode === 3}
        />
      )}
    </section>
  );
}
function LocalRig({
  tracks,
  volume,
  studio,
  crate,
  queue,
  bpm,
  tempo,
  code,
  write,
}: Props & {
  studio: boolean;
  crate: number[];
  queue: React.Dispatch<React.SetStateAction<number[]>>;
  bpm: number;
  tempo: (b: number) => void;
  code: string;
  write: (s: string) => void;
}) {
  const [epoch, session] = useState(0),
    [message, say] = useState(""),
    [cross, fade] = useState(0.5),
    [meters, show] = useState<DeckState[]>([
      [0, false, true, false],
      [0, false, true, false],
    ]),
    [busy, wait] = useState(false),
    [running, live] = useState(false),
    [ports, devices] = useState<[string, string][]>([]),
    [input, connect] = useState(""),
    [active, pulse] = useState(-1);
  const flash = useRef(0);
  function fail(e: unknown) {
    say(String(e));
  }
  useEffect(() => {
    let open = true;
    invoke<number>("reset_stage")
      .then((n) => {
        if (open) session(n);
      })
      .catch(fail);
    return () => {
      open = false;
      clearTimeout(flash.current);
      void invoke("reset_stage");
    };
  }, []);
  useEffect(() => {
    if (!epoch) return;
    let open = true,
      pending = false;
    const update = async () => {
      if (pending) return;
      pending = true;
      try {
        const m = await invoke<DeckState[]>("mix", { epoch, cross, volume });
        if (open) show(m);
      } catch (e) {
        if (open) fail(e);
      } finally {
        pending = false;
      }
    };
    update();
    const timer = setInterval(update, 125);
    return () => {
      open = false;
      clearInterval(timer);
    };
  }, [epoch, cross, volume]);
  function strike(pad: number, velocity = 127) {
    pulse(pad);
    clearTimeout(flash.current);
    flash.current = window.setTimeout(() => pulse(-1), 140);
    invoke("strike", { epoch, pad, volume: (volume * velocity) / 127 }).catch(
      fail,
    );
  }
  useEffect(() => {
    if (!epoch) return;
    const off = listen<[number, number, number]>(
      "raga-pad",
      ({ payload: [n, pad, v] }) => {
        if (n === epoch) strike(pad, v);
      },
    );
    return () => {
      void off.then((f) => f()).catch(fail);
    };
  }, [epoch, volume]);
  async function midi(port: string) {
    try {
      devices(await invoke("midi", { epoch, port: port || null }));
      connect(port);
    } catch (e) {
      connect("");
      fail(e);
    }
  }
  async function run(start: boolean) {
    wait(true);
    say("");
    try {
      await invoke("live", { epoch, code: start ? code : null, bpm, volume });
      live(start);
      if (start) localStorage.setItem("raga.live", code);
    } catch (e) {
      fail(e);
    } finally {
      wait(false);
    }
  }
  async function save() {
    try {
      if (await invoke("crate_export", { ids: crate }))
        say("Playlist saved · import the M3U8 in Mixxx");
    } catch (e) {
      fail(e);
    }
  }
  const options = tracks.filter((t) => !t.error);
  return (
    <>
      <div className="perfTop">
        <small>
          {studio ? "BLOOM / D MINOR PENTATONIC" : "LOCAL AUDIO / TWO DECKS"}
        </small>
        <output onClick={() => say("")}>{message}</output>
      </div>
      {studio && <Bloom {...{ epoch, volume, fail }} />}
      <div className="console" style={studio ? { display: "none" } : undefined}>
        {[0, 1].map((side) => (
          <Deck
            key={side}
            {...{ side, epoch, fail, tracks: options }}
            meter={meters[side]}
            add={(id) => queue((c) => [...c, id])}
          />
        ))}
        <div className="blend">
          <span>A</span>
          <input
            aria-label="Crossfader"
            type="range"
            min="0"
            max="1"
            step=".01"
            value={cross}
            onChange={(e) => fade(+e.target.value)}
          />
          <span>B</span>
          <button onClick={() => fade(0.5)}>Center</button>
        </div>
      </div>
      <div className="rig">
        <div>
          <div className="perfTop">
            <small>LIVE PATTERN</small>
            <label>
              {bpm} BPM{" "}
              <input
                aria-label="Live tempo"
                type="range"
                min="60"
                max="200"
                value={bpm}
                onChange={(e) => tempo(+e.target.value)}
              />
            </label>
            <button
              className="hit"
              disabled={!epoch || busy}
              onClick={() => run(true)}
            >
              {running ? "Apply" : "Run loop"}
            </button>
            <button disabled={!running || busy} onClick={() => run(false)}>
              Stop loop
            </button>
          </div>
          <textarea
            spellCheck={false}
            aria-label="Live pattern"
            value={code}
            maxLength={2048}
            onChange={(e) => write(e.target.value)}
            onKeyDown={(e) => {
              if ((e.metaKey || e.ctrlKey) && e.key === "Enter" && !busy)
                run(true);
            }}
          />
          <p>
            kick · clap · hat · glass · rim · rain · bass · keys
            <br />
            16 steps per line　 . rest　o soft　x hit　X accent　 + optional
            MIDI note
          </p>
        </div>
        <div>
          <div className="perfTop">
            <small>PADS / MIDI 36–41</small>
            <button disabled={!epoch} onClick={() => midi("")}>
              Scan inputs
            </button>
            <select
              aria-label="MIDI input"
              value={input}
              onChange={(e) => midi(e.target.value)}
            >
              <option value="">MIDI off</option>
              {ports.map(([id, name]) => (
                <option value={id} key={id}>
                  {name}
                </option>
              ))}
            </select>
          </div>
          <div className="triggers">
            {names.map((n, i) => (
              <button
                key={n}
                disabled={!epoch}
                className={active === i ? "hit" : ""}
                onClick={() => strike(i)}
              >
                {n}
              </button>
            ))}
          </div>
          <div className="perfTop">
            <small>CRATE / {crate.length}</small>
            <button disabled={!crate.length} onClick={save}>
              Export M3U8
            </button>
          </div>
          {crate.map((id, i) => (
            <button
              key={i}
              title="Remove from crate"
              onClick={() => queue(crate.filter((_, k) => k !== i))}
            >
              {tracks.find((t) => t.id === id)?.title ?? "Missing track"} ×
            </button>
          ))}
          <p>Playlist files contain local paths. Audio stays on this device.</p>
        </div>
      </div>
    </>
  );
}
function Deck({
  side,
  epoch,
  meter: [pos, playing, ended, failed],
  tracks,
  add,
  fail,
}: {
  side: number;
  epoch: number;
  meter: DeckState;
  tracks: Track[];
  add: (n: number) => void;
  fail: (e: unknown) => void;
}) {
  const [choice, pick] = useState<number>(),
    [loaded, set] = useState<number>(),
    [busy, wait] = useState(false),
    [rate, speed] = useState(1),
    [cue, mark] = useState(0);
  const track =
    tracks.find((t) => t.id === (choice ?? loaded)) ??
    tracks[side] ??
    tracks[0];
  const name = side ? "B" : "A";
  const ready = track && loaded === track.id;
  const send = (action: string, value = 0) =>
    invoke("deck", { epoch, side, action, value, id: track.id });
  async function toggle() {
    wait(true);
    try {
      if (!ready || ended || failed) {
        await send("load");
        set(track.id);
        speed(1);
        mark(0);
        await send("play");
      } else await send(playing ? "pause" : "play");
    } catch (e) {
      fail(e);
    } finally {
      wait(false);
    }
  }
  return (
    <div className={"turntable side" + side}>
      <div
        className="record"
        style={{ transform: "rotate(" + pos * 180 + "deg)" }}
      >
        <b>{name}</b>
      </div>
      <div className="channel">
        <div className="perfTop">
          <small>
            DECK {name}
            {failed ? " · SEEK FAILED · RELOAD" : ""}
          </small>
          <span>
            {clock(ready ? pos : 0)} / {clock(track?.seconds ?? 0)}
          </span>
        </div>
        <select
          aria-label={"Deck " + name}
          disabled={busy || playing}
          value={track?.id ?? ""}
          onChange={(e) => {
            set(undefined);
            pick(+e.target.value);
            mark(0);
            speed(1);
          }}
        >
          {tracks.map((t) => (
            <option key={t.id} value={t.id}>
              {t.title} · {t.artist}
            </option>
          ))}
        </select>
        <input
          aria-label={"Seek " + name}
          type="range"
          min="0"
          max={track?.seconds || 1}
          step=".1"
          disabled={!ready || ended || failed}
          value={ready ? pos : 0}
          onChange={(e) => send("seek", +e.target.value).catch(fail)}
        />
        <div className="perfTop">
          <button
            className="hit"
            disabled={!track || !epoch || busy}
            onClick={toggle}
          >
            {playing ? "Pause" : "Play"} {name}
          </button>
          <button
            disabled={!ready || ended || failed}
            onClick={() => mark(pos)}
          >
            Set cue
          </button>
          <button
            disabled={!ready || ended || failed}
            onClick={() => send("seek", cue).catch(fail)}
          >
            ↶ {clock(cue)}
          </button>
          <button disabled={!track} onClick={() => add(track.id)}>
            + Crate
          </button>
        </div>
        <label>
          Rate　{rate.toFixed(2)}×{" "}
          <input
            aria-label={"Rate " + name}
            type="range"
            min=".75"
            max="1.25"
            step=".01"
            disabled={!ready || ended || failed}
            value={rate}
            onChange={(e) => {
              const v = +e.target.value;
              speed(v);
              send("rate", v).catch(fail);
            }}
          />
        </label>
      </div>
    </div>
  );
}

const keys = "asdghjkl",
  pitches = ["D4", "F4", "G4", "A4", "C5", "D5", "F5", "G5"];
function Bloom({
  epoch,
  volume,
  fail,
}: {
  epoch: number;
  volume: number;
  fail: (e: unknown) => void;
}) {
  const [light, tone] = useState(0.6),
    [space, echo] = useState(0.7),
    [last, set] = useState({ note: 0, count: 0 });
  function hit(note: number) {
    if (!epoch) return;
    set((old) => ({ note, count: old.count + 1 }));
    void invoke("chime", { epoch, note, light, space, volume }).catch(fail);
  }
  useEffect(() => {
    function play(e: KeyboardEvent) {
      if (
        e.repeat ||
        e.ctrlKey ||
        e.altKey ||
        e.metaKey ||
        e.key.length !== 1 ||
        document.querySelector('[role="dialog"],.overlay') ||
        (e.target instanceof Element &&
          e.target.closest("input,textarea,select,[contenteditable]"))
      )
        return;
      const note = keys.indexOf(e.key.toLowerCase());
      if (note >= 0) hit(note);
    }
    window.addEventListener("keydown", play);
    return () => window.removeEventListener("keydown", play);
  });
  return (
    <div className="bloom">
      <svg viewBox="-110 -110 220 220" aria-hidden="true">
        <g key={last.count}>
          {Array.from({ length: 36 }, (_, i) => (
            <ellipse
              key={i}
              rx={22 + light * 22}
              ry={54 + space * 15}
              cy={-24 - last.note}
              stroke={i % 3 ? "#c4fa85" : "#73ffec"}
              transform={"rotate(" + i * (10 + last.note * 5) + ")"}
            />
          ))}
        </g>
      </svg>
      <div>
        <div className="perfTop">
          <h1>Bloom</h1>
          <small>GLASS KEYS</small>
          <strong>{last.count ? pitches[last.note] : "—"}</strong>
        </div>
        <div className="tones">
          <label>
            Light
            <input
              type="range"
              min="0"
              max="1"
              step=".01"
              value={light}
              onChange={(e) => tone(+e.target.value)}
            />
          </label>
          <label>
            Space
            <input
              type="range"
              min="0"
              max="1"
              step=".01"
              value={space}
              onChange={(e) => echo(+e.target.value)}
            />
          </label>
        </div>
        <div className="notes">
          {pitches.map((pitch, i) => (
            <button
              key={i}
              disabled={!epoch}
              className={last.count && last.note === i ? "hit" : ""}
              onClick={() => hit(i)}
            >
              {pitch}
              <span>{keys[i].toUpperCase()}</span>
            </button>
          ))}
        </div>
        <p>
          Run the loop below, then play A · G · K · J. Let the echoes overlap.
          Return to Native to check any playing decks.
        </p>
      </div>
    </div>
  );
}
