import { useEffect, useRef, useState, type CSSProperties } from "react";
import {
  Play,
  Square,
  Circle,
  Volume2,
  VolumeX,
  Undo2,
  Download,
  Copy,
  Mic,
} from "lucide-react";
import {
  KIT,
  instruments,
  patch,
  withPatch,
  blank,
  MAX_BARS,
  MAX_PATTERNS,
  barName,
  colors,
  drums,
  drumKeys,
  marker,
  pianoKeys,
  pitch,
  seed,
  setNote,
  sounds,
  validScore,
  type Note,
  type Score,
} from "./score";
import { invoke } from "@tauri-apps/api/core";
import { Player, exportScore, loadSounds } from "./producerAudio";
import { VoiceTake } from "./VoiceTake";
import "./producer.css";

const storage = "raga.producer.v1";
export const producerShortcuts = {
  P: "Open Ensemble",
  "1–8": "Workspaces",
  Space: "Play or stop",
  R: "Record pattern",
  Q: "Next channel",
  "A W S E D F T G Y H U J K": "Piano keys",
  "Z X C V B N M ,": "Drums",
  "[ / ]": "Octave down / up",
  "Arrows / Enter": "Move / toggle note",
  "Shift + key": "Write and advance",
  "− / +": "Note length",
  "Shift + ← / →": "Resize note",
  O: "Pattern / song",
  "L / Shift + L": "Next / previous pattern",
  "⌘ / Ctrl + Z": "Undo",
  "⌘ / Ctrl + S": "Save WAV",
  Esc: "Close help",
};
function restore(): Score {
  try {
    const s = JSON.parse(localStorage.getItem(storage) ?? "null");
    if (validScore(s)) return s;
  } catch {}
  return blank();
}
type Held = {
  off: () => void;
  start: number;
  note?: Note;
  bar: number;
  id: string;
};
const range = (n: number) => Array.from({ length: n }, (_, i) => i);
const tint = (i: number) => ({ "--tone": colors[i] }) as CSSProperties;
const identity = (lane: number, key: number) => lane + ":" + key;
export function Producer({
  volume,
  setVolume,
  help,
}: {
  volume: number;
  setVolume: (v: number) => void;
  help: () => void;
}) {
  const [s, set] = useState(restore),
    [voice, showVoice] = useState(false),
    [bar, pattern] = useState(0),
    [lane, channel] = useState(0),
    [octaves, tune] = useState([60, 60, 60, 36]),
    [length, size] = useState(2),
    [accent, strong] = useState(false),
    [playing, run] = useState(false),
    [recording, arm] = useState(false),
    [song, arrange] = useState(false),
    [head, paint] = useState([-1, -1]),
    [position, point] = useState([0, 0]),
    [down, press] = useState<string[]>([]),
    [ready, loaded] = useState(false),
    [busy, wait] = useState(false),
    [message, say] = useState(""),
    [saved, status] = useState(true);
  const audio = useRef<Player | null>(null),
    held = useRef(new Map<string, Held>()),
    history = useRef<Score[]>([]),
    current = useRef(s),
    group = useRef(""),
    followCell = useRef(false),
    grid = useRef<(HTMLButtonElement | null)[]>([]);
  const channelNames = sounds.map((name, i) =>
    i === KIT ? name : instruments[patch(s, i)],
  );
  const kit = lane === KIT,
    root = kit ? 0 : octaves[lane],
    count = kit ? 8 : 13;
  const order = song ? s.order : [bar],
    visible = playing && song ? (s.order[head[0]] ?? bar) : bar;
  const notes = s.patterns[visible],
    locked = playing && song;
  function commit(next: Score, kind = "") {
    if (!kind || group.current !== kind) {
      history.current.push(current.current);
      if (history.current.length > 64) history.current.shift();
    }
    group.current = kind;
    current.current = next;
    set(next);
    say("");
  }
  function undo() {
    if (playing) stop();
    const prev = history.current.pop();
    if (prev) {
      pattern((i) => Math.min(i, prev.patterns.length - 1));
      current.current = prev;
      set(prev);
      group.current = "";
      say("");
    }
  }
  function session() {
    const a = (audio.current ??= new Player(() => current.current, volume));
    void a.resume().catch((e) => {
      if (audio.current === a) {
        stop();
        say(String(e));
      }
    });
    return a;
  }
  function release(code: string) {
    const h = held.current.get(code);
    if (!h) return;
    h.off();
    held.current.delete(code);
    press([...held.current.values()].map((v) => v.id));
    const n = h.note;
    if (n && audio.current && current.current.patterns[h.bar].includes(n)) {
      const len = Math.min(
        16,
        Math.max(1, Math.round(audio.current.clock() - h.start)),
      );
      if (n.len !== len)
        commit(setNote(current.current, h.bar, { ...n, len }), "take");
    }
  }
  function lift() {
    for (const k of held.current.keys()) release(k);
  }
  function stop() {
    lift();
    audio.current?.close();
    audio.current = null;
    run(false);
    arm(false);
    paint([-1, -1]);
  }
  function start() {
    if (!ready || busy) return;
    try {
      session().start(
        order,
        (slot, step) => paint([slot, step]),
        song ? stop : undefined,
      );
      run(true);
      say("");
      return true;
    } catch (e) {
      stop();
      say(String(e));
    }
  }
  function record() {
    if (song || !ready) return;
    if (recording) lift();
    if (!playing && !start()) return;
    group.current = "";
    arm(!recording);
  }
  useEffect(() => {
    let active = true;
    loadSounds()
      .then(() => {
        if (active) loaded(true);
      })
      .catch((e) => {
        if (active) say(String(e));
      });
    return () => {
      active = false;
      audio.current?.close();
      audio.current = null;
    };
  }, []);
  useEffect(() => {
    audio.current?.volume(volume);
  }, [volume]);
  useEffect(() => {
    try {
      localStorage.setItem(storage, JSON.stringify(s));
      status(true);
    } catch {
      status(false);
    }
  }, [s]);
  useEffect(() => {
    if (bar === 0) {
      document.querySelector(".producer .patterns")?.scrollTo(0, 0);
      return;
    }
    document
      .querySelector(".producer .patterns [aria-pressed=true]")
      ?.scrollIntoView({ block: "nearest", inline: "nearest" });
  }, [bar]);
  useEffect(() => {
    if (song && playing)
      document
        .querySelector(".producer .clip[aria-pressed=true]")
        ?.scrollIntoView({ block: "nearest", inline: "nearest" });
  }, [head[0], song, playing]);
  function choose(i: number) {
    if (i === lane) return;
    followCell.current =
      document.activeElement?.classList.contains("prStep") ?? false;
    channel(i);
    point([Math.min(position[0], i === KIT ? 7 : 12), position[1]]);
  }
  useEffect(() => {
    if (followCell.current) {
      followCell.current = false;
      grid.current[position[0] * 16 + position[1]]?.focus();
    }
  }, [lane, position]);
  function move(row: number, col: number) {
    const r = (row + count) % count,
      j = (col + 16) % 16;
    point([r, j]);
    grid.current[r * 16 + j]?.focus();
  }
  function write(n: Note, erase = false, kind = "") {
    const next = setNote(current.current, bar, n, erase);
    if (!erase)
      next.muted = next.muted.map((v, i) => (i === n.lane ? false : v));
    commit(next, kind);
  }
  function note(i: number, key: number, j: number): Note {
    return { lane: i, key, step: j, len: i === KIT ? 1 : length, accent };
  }
  function hit(code: string, i: number, key: number, advance = false) {
    if (!ready || held.current.has(code)) return;
    try {
      const a = session(),
        n = note(i, key, position[1]);
      const off = a.play(n, i !== KIT && !advance);
      const h: Held = { off, start: a.clock(), bar, id: identity(i, key) };
      if (advance && !locked) {
        write(n);
        if (i === lane) move(key - root, n.step + 1);
      } else if (recording) {
        n.step = a.record(n);
        write(n, false, "take");
        if (i !== KIT) h.note = n;
      }
      held.current.set(code, h);
      press([...held.current.values()].map((v) => v.id));
    } catch (e) {
      say(String(e));
    }
  }
  function edit(r: number, j: number) {
    if (locked || !ready) return;
    point([r, j]);
    const n = note(lane, root + r, j);
    const erase = notes.some((old) => marker(old) === marker(n));
    write(n, erase);
    if (!erase && !playing) {
      try {
        session().play(n);
      } catch (e) {
        say(String(e));
      }
    }
  }
  function octave(delta: number) {
    if (!kit)
      tune((old) =>
        old.map((v, i) =>
          i === lane ? Math.max(24, Math.min(72, v + delta * 12)) : v,
        ),
      );
  }
  async function project(saveCopy: boolean) {
    if (playing || busy) return;
    wait(true);
    say("");
    try {
      const result = await invoke<string | null>("producer_project", {
        data: saveCopy ? JSON.stringify({ version: 1, score: s }) : null,
      });
      if (result === null) return;
      if (saveCopy) {
        say(result);
        return;
      }
      const file = JSON.parse(result);
      if (file?.version !== 1 || !validScore(file.score))
        throw Error("Invalid or unsupported Raga project.");
      stop();
      commit(file.score);
      pattern(file.score.order[0]);
      arrange(true);
      say("Project opened · Undo restores the previous draft");
    } catch (e) {
      say(e instanceof SyntaxError ? "Invalid Raga project." : String(e));
    } finally {
      wait(false);
    }
  }
  async function save() {
    if (busy || !ready) return;
    wait(true);
    say("");
    try {
      say(await exportScore(s, order, song));
    } catch (e) {
      say(String(e));
    } finally {
      wait(false);
    }
  }
  useEffect(() => {
    function key(e: KeyboardEvent) {
      if (
        e.altKey ||
        e.isComposing ||
        document.querySelector('[role="dialog"]') ||
        e.defaultPrevented
      )
        return;
      const k = e.key.toLowerCase(),
        target = e.target;
      if (
        target instanceof HTMLElement &&
        (target.isContentEditable ||
          target.closest("textarea,select,input:not([type=range])"))
      )
        return;
      if (e.ctrlKey || e.metaKey) {
        if (!e.shiftKey && ["s", "z"].includes(k)) {
          e.preventDefault();
          if (!e.repeat) k === "s" ? void save() : undo();
        }
        return;
      }
      if (k.startsWith("arrow") && !(target instanceof HTMLInputElement)) {
        e.preventDefault();
        if (
          !locked &&
          !kit &&
          e.shiftKey &&
          (k === "arrowleft" || k === "arrowright")
        ) {
          const selected = notes.find(
            (n) =>
              n.lane === lane &&
              n.key === root + position[0] &&
              n.step === position[1],
          );
          if (selected)
            write(
              {
                ...selected,
                len: Math.min(
                  16,
                  Math.max(1, selected.len + (k === "arrowright" ? 1 : -1)),
                ),
              },
              false,
              "resize" + bar + marker(selected),
            );
          return;
        }
        move(
          position[0] +
            (kit ? -1 : 1) * (k === "arrowup" ? 1 : k === "arrowdown" ? -1 : 0),
          position[1] + (k === "arrowright" ? 1 : k === "arrowleft" ? -1 : 0),
        );
        return;
      }
      if (k === "?") {
        help();
        return;
      }
      if (k === " ") {
        e.preventDefault();
        if (!e.repeat) playing ? stop() : start();
        return;
      }
      if (e.repeat || k.length !== 1) return;
      if (k === "r") record();
      if (k === "o" && !playing) arrange(!song);
      if (k === "l" && !playing) {
        pattern(
          (bar + (e.shiftKey ? s.patterns.length - 1 : 1)) % s.patterns.length,
        );
        arrange(false);
      }
      if (k === "q") choose((lane + 1) % sounds.length);
      if (k === "[" || k === "]") octave(k === "[" ? -1 : 1);
      if (k === "-" || k === "+" || k === "=")
        size(Math.max(1, Math.min(16, length + (k === "-" ? -1 : 1))));
      const p = pianoKeys.indexOf(k),
        d = drumKeys.indexOf(e.code === "Comma" && e.shiftKey ? "," : k);
      if (!kit && p >= 0) hit(e.code || k, lane, root + p, e.shiftKey);
      if (d >= 0) hit(e.code || k, KIT, d, e.shiftKey && kit);
    }
    function up(e: KeyboardEvent) {
      release(e.code || e.key.toLowerCase());
    }
    window.addEventListener("keydown", key);
    window.addEventListener("keyup", up);
    window.addEventListener("blur", lift);
    return () => {
      window.removeEventListener("keydown", key);
      window.removeEventListener("keyup", up);
      window.removeEventListener("blur", lift);
    };
  });
  function playable(i: number, k: number) {
    const id = identity(i, k),
      code = "pad" + id;
    return {
      disabled: !ready,
      "aria-pressed":
        down.includes(id) ||
        notes.some(
          (n) =>
            n.lane === i && n.key === k && n.step === head[1] && !s.muted[i],
        ),
      onPointerDown: (e: React.PointerEvent<HTMLButtonElement>) => {
        if (e.button === 0) {
          e.currentTarget.setPointerCapture(e.pointerId);
          hit(code, i, k);
        }
      },
      onLostPointerCapture: () => release(code),
      onClick: (e: React.MouseEvent) => {
        if (e.detail === 0) {
          hit(code, i, k);
          release(code);
        }
      },
    };
  }
  return (
    <section className="producer" style={tint(lane)}>
      {voice && (
        <VoiceTake
          s={s}
          lane={lane}
          bar={bar}
          volume={volume}
          close={() => showVoice(false)}
          apply={(score, key) => {
            commit(score);
            arrange(false);
            showVoice(false);
            tune((old) =>
              old.map((v, i) =>
                i === lane ? Math.min(72, Math.floor(key / 12) * 12) : v,
              ),
            );
          }}
        />
      )}
      <div className="prTransport">
        <h1>Producer</h1>
        <button
          className="voiceBtn"
          disabled={!ready || kit || playing}
          title={
            kit
              ? "Select a melodic channel"
              : playing
                ? "Stop playback first"
                : "Turn a hummed melody into editable notes"
          }
          onClick={() => {
            stop();
            showVoice(true);
          }}
        >
          <Mic />
          Voice to notes
        </button>
        <button
          className="prPlay"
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
              {ready ? (song ? "Play song" : "Play pattern") : "Loading…"}
            </>
          )}
        </button>
        <button
          className="prRec"
          disabled={!ready || song}
          title={song ? "Choose Pattern to record" : "R · Record"}
          aria-pressed={recording}
          onClick={record}
        >
          <Circle />
          {recording ? "Finish take" : "Record"}
        </button>
        <label>
          {" "}
          BPM
          <input
            key={s.bpm}
            aria-label="Producer tempo"
            type="number"
            min={70}
            max={160}
            defaultValue={s.bpm}
            disabled={playing}
            onKeyDown={(e) => {
              if (e.key === "Enter") e.currentTarget.blur();
            }}
            onBlur={(e) => {
              const bpm = e.target.value
                ? Math.max(70, Math.min(160, Math.round(+e.target.value)))
                : s.bpm;
              e.target.value = String(bpm);
              if (bpm !== s.bpm) commit({ ...current.current, bpm }, "tempo");
            }}
          />
        </label>
        <button disabled={!history.current.length} onClick={undo}>
          <Undo2 />
          Undo
        </button>
        <button disabled={busy || !ready} onClick={save}>
          <Download />
          {busy ? "Saving…" : "Save WAV"}
        </button>
        <button onClick={help} aria-label="Producer shortcuts">
          ?
        </button>
      </div>
      <div className="prLayout">
        <aside className="rack">
          <div className="prLine">
            <strong>Channels</strong>
            <small>Q · next</small>
          </div>
          {channelNames.map((name, i) => (
            <div
              className={"channelStrip" + (i === lane ? " chosen" : "")}
              key={i}
              style={tint(i)}
            >
              <button aria-pressed={i === lane} onClick={() => choose(i)}>
                <i />
                {name}
              </button>
              <button
                aria-label={(s.muted[i] ? "Unmute " : "Mute ") + name}
                onClick={() =>
                  commit({
                    ...s,
                    muted: s.muted.map((m, j) => (j === i ? !m : m)),
                  })
                }
              >
                {s.muted[i] ? <VolumeX /> : <Volume2 />}
              </button>
              <input
                type="range"
                aria-label={name + " level"}
                min={0}
                max={100}
                value={s.levels[i]}
                onChange={(e) =>
                  commit(
                    {
                      ...s,
                      levels: s.levels.map((x, j) =>
                        i === j ? +e.target.value : x,
                      ),
                    },
                    "level" + i,
                  )
                }
              />
              <small>{s.levels[i]}</small>
            </div>
          ))}
          <label>
            Swing {s.swing}%
            <input
              type="range"
              aria-label="Swing"
              min="0"
              max="40"
              disabled={playing}
              value={s.swing}
              onChange={(e) =>
                commit({ ...s, swing: +e.target.value }, "swing")
              }
            />
          </label>
        </aside>
        <div className="prEditor">
          <div className="prLine">
            <strong>{kit ? "Drum machine" : "Piano roll"}</strong>
            <span>{barName(visible)}</span>
            {!kit && (
              <select
                aria-label="Channel instrument"
                value={patch(s, lane)}
                onChange={(e) => {
                  commit(withPatch(s, lane, +e.target.value));
                  e.target.blur();
                }}
              >
                {instruments.map((name, i) => (
                  <option value={i} key={name}>
                    {name}
                  </option>
                ))}
              </select>
            )}
            {!kit && (
              <>
                <button
                  disabled={root === 24}
                  aria-label="Octave down"
                  onClick={() => octave(-1)}
                >
                  −
                </button>
                <small>
                  {pitch(root)} – {pitch(root + 12)}
                </small>
                <button
                  disabled={root === 72}
                  aria-label="Octave up"
                  onClick={() => octave(1)}
                >
                  +
                </button>
                <label>
                  Length{" "}
                  <select
                    value={length}
                    onChange={(e) => {
                      size(+e.target.value);
                      e.target.blur();
                    }}
                  >
                    {range(16).map((i) => (
                      <option key={i}>{i + 1}</option>
                    ))}
                  </select>
                </label>
              </>
            )}
            <button aria-pressed={accent} onClick={() => strong(!accent)}>
              Accent
            </button>
          </div>
          <div className={"roll" + (kit ? " beats" : "")}>
            <div className="prRow ruler">
              <small>1/16</small>
              {range(16).map((j) => (
                <small key={j} className={head[1] === j ? "lit" : ""}>
                  {j % 4 === 0 ? j / 4 + 1 : "·"}
                </small>
              ))}
            </div>
            {(kit ? range(count) : range(count).reverse()).map((r) => {
              const key = root + r,
                label = kit ? drums[r] : pitch(key),
                line = notes.filter((n) => n.lane === lane && n.key === key);
              return (
                <div
                  key={r}
                  className={"prRow" + (label.includes("♯") ? " black" : "")}
                >
                  <button
                    className="ivory"
                    aria-label={"Play " + label}
                    {...playable(lane, key)}
                  >
                    <kbd>{(kit ? drumKeys : pianoKeys)[r].toUpperCase()}</kbd>
                    {label}
                  </button>
                  {range(16).map((j) => {
                    const n = line.find((n) => n.step === j),
                      tail = line.some((n) => j > n.step && j < n.step + n.len);
                    return (
                      <button
                        key={j}
                        ref={(el) => {
                          grid.current[r * 16 + j] = el;
                        }}
                        tabIndex={
                          position[0] === r && position[1] === j ? 0 : -1
                        }
                        aria-label={label + " step " + (j + 1)}
                        aria-pressed={!!n}
                        aria-disabled={locked}
                        onFocus={() => point([r, j])}
                        onClick={() => edit(r, j)}
                        className={
                          "prStep" +
                          (n?.accent ? " accent" : "") +
                          (tail && !n ? " tail" : "") +
                          (head[1] === j ? " now" : "")
                        }
                      />
                    );
                  })}
                </div>
              );
            })}
          </div>
          <div className="prLine prHints">
            <small>
              {locked
                ? "Song playing · Stop to edit patterns"
                : recording
                  ? "Recording · hold keys for longer notes"
                  : kit
                    ? "Z X C V B N M , · play drums"
                    : "A W S E D F T G Y H U J K · hold keys for chords"}
            </small>
            {!kit && (
              <label>
                Tone
                <input
                  type="range"
                  min="0"
                  max="100"
                  aria-label={channelNames[lane] + " tone"}
                  value={s.tone[lane]}
                  onChange={(e) =>
                    commit(
                      {
                        ...s,
                        tone: s.tone.map((v, i) =>
                          i === lane ? +e.target.value : v,
                        ),
                      },
                      "tone" + lane,
                    )
                  }
                />
              </label>
            )}
            <button
              disabled={locked}
              onClick={() =>
                commit({
                  ...s,
                  patterns: s.patterns.map((p, i) =>
                    i === bar ? p.filter((n) => n.lane !== lane) : p,
                  ),
                })
              }
            >
              Clear part
            </button>
          </div>
        </div>
      </div>
      <div className="prKit" style={tint(KIT)}>
        <button
          aria-label="Switch drum sound"
          onClick={() => commit({ ...s, club: !s.club })}
        >
          {s.club ? "Club kit" : "Room kit"} ⇄
        </button>
        {drums.map((name, i) => (
          <button key={i} {...playable(KIT, i)}>
            <kbd>{drumKeys[i].toUpperCase()}</kbd>
            {name}
          </button>
        ))}
      </div>
      <div className="prArrange">
        <div className="prLine">
          <button
            disabled={playing}
            aria-pressed={!song}
            onClick={() => arrange(false)}
          >
            Pattern
          </button>
          <div className="timeline patterns">
            {s.patterns.map((p, i) => (
              <button
                disabled={playing}
                key={i}
                title={p.length + " notes"}
                aria-label={"Pattern " + barName(i)}
                aria-pressed={bar === i && !song}
                onClick={() => {
                  pattern(i);
                  arrange(false);
                }}
              >
                {barName(i)}
              </button>
            ))}
          </div>
          <button
            aria-label="Add pattern"
            disabled={playing || s.patterns.length >= MAX_PATTERNS}
            onClick={() => {
              commit({ ...s, patterns: [...s.patterns, []] });
              pattern(s.patterns.length);
              arrange(false);
            }}
          >
            + Pattern
          </button>
          <button
            disabled={playing}
            onClick={() => {
              const dest = (bar + 1) % s.patterns.length;
              commit({
                ...s,
                patterns: s.patterns.map((p, i) =>
                  i === dest ? [...s.patterns[bar]] : p,
                ),
              });
              pattern(dest);
              arrange(false);
            }}
            title="Overwrite the next pattern · Undo to restore"
          >
            <Copy />
            Copy to {barName((bar + 1) % s.patterns.length)}
          </button>
          <button
            disabled={playing}
            onClick={() =>
              commit({
                ...s,
                patterns: s.patterns.map((p, i) => (i === bar ? [] : p)),
              })
            }
          >
            Clear {barName(bar)}
          </button>
          <button
            disabled={playing}
            title="Clear all patterns and reset instruments · Undo to restore"
            onClick={() => {
              commit(blank());
              pattern(0);
              arrange(false);
            }}
          >
            Blank
          </button>
          <button
            disabled={playing}
            onClick={() => {
              commit(seed());
              pattern(0);
              arrange(false);
            }}
          >
            Starter
          </button>
        </div>
        <div className="prLine">
          <button
            disabled={playing}
            aria-pressed={song}
            onClick={() => arrange(true)}
          >
            Song
          </button>
          <div className="timeline songBars">
            {s.order.map((v, i) => (
              <button
                className="clip"
                key={i}
                aria-label={"Bar " + (i + 1) + " pattern " + barName(v)}
                title="Cycle pattern"
                disabled={playing}
                aria-pressed={playing && song && head[0] === i}
                onClick={() =>
                  commit({
                    ...s,
                    order: s.order.map((n, j) =>
                      j === i ? (n + 1) % s.patterns.length : n,
                    ),
                  })
                }
              >
                {barName(v)}
              </button>
            ))}
          </div>
          <button
            disabled={playing || s.order.length >= MAX_BARS}
            onClick={() => commit({ ...s, order: [...s.order, bar] })}
          >
            + {barName(bar)}
          </button>
          <button
            aria-label="Remove last bar"
            disabled={playing || s.order.length === 1}
            onClick={() => commit({ ...s, order: s.order.slice(0, -1) })}
          >
            −
          </button>
          <small>{s.order.length} bars · Tap to cycle</small>
        </div>
      </div>
      <div className="prLine prStatus">
        <button disabled={busy || playing} onClick={() => project(false)}>
          Open project
        </button>
        <button disabled={busy || playing} onClick={() => project(true)}>
          Save project as…
        </button>
        <small>
          {saved ? "Draft saved locally" : "Storage unavailable"} ·{" "}
          {song ? s.order.length + " bars" : "Pattern " + barName(bar)}
        </small>
        <output role="status">{message}</output>
        <label>
          Volume{" "}
          <input
            type="range"
            min="0"
            max="1"
            step=".01"
            aria-label="Producer volume"
            value={volume}
            onChange={(e) => setVolume(+e.target.value)}
          />
        </label>
      </div>
    </section>
  );
}
