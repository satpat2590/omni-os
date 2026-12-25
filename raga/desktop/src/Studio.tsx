import { useEffect, useRef, useState } from "react";
import { invoke } from "@tauri-apps/api/core";
import { Undo2, Redo2, Play, Square, Download } from "lucide-react";
import type { Track, Status } from "./library";
import {
  readSession,
  synth,
  type Pad,
  type Hit,
  type Pattern,
  type Project,
  type Session,
} from "./studioSession";
import "./studio.css";

type Revision = { session: Session; index: number };
type Props = { lab: boolean; library: Track[]; volume: number };
const range = (n: number) => Array.from({ length: n }, (_, i) => i);
const sounds = ["Kick", "Clap", "Shaker", "Glass", "Rim", "Rain"];
const padName = (p: Pad) =>
  typeof p.voice === "string" ? p.voice : (sounds[p.voice.Sample] ?? "Local");
const key = "raga.studio.v1";
const pitch = (n: number) =>
  "C C♯ D D♯ E F F♯ G G♯ A A♯ B".split(" ")[n % 12] + (Math.floor(n / 12) - 1);
function slider(
  label: string,
  value: number,
  min: number,
  max: number,
  step: number,
  set: (n: number) => void,
) {
  return (
    <label className="knob" key={label}>
      {label}
      <b>{Number(value.toFixed(3))}</b>
      <input
        type="range"
        aria-label={label}
        {...{ min, max, step, value }}
        onChange={(e) => set(+e.target.value)}
      />
    </label>
  );
}
export function Studio(props: Props) {
  const [factory, set] = useState<Project>(),
    [error, fail] = useState("");
  useEffect(() => {
    invoke<Project>("studio_default")
      .then(set)
      .catch((e) => fail(String(e)));
    return () => {
      void invoke("studio_stop");
    };
  }, []);
  return factory ? (
    <Editor {...props} factory={factory} />
  ) : (
    <p>{error || "Loading instruments…"}</p>
  );
}
function Editor({
  factory,
  lab,
  library,
  volume,
}: Props & { factory: Project }) {
  const fresh = (): Session => ({
    project: factory,
    tracks: Array(16).fill(null),
  });
  const [initial] = useState(() => {
    try {
      const raw = localStorage.getItem(key);
      return {
        session: raw === null ? fresh() : readSession(raw),
        warning: "",
      };
    } catch {
      return {
        session: fresh(),
        warning:
          "Could not read the Studio draft. Editing will replace it. You can still load a snapshot.",
      };
    }
  });
  const [session, commit] = useState<Session>(initial.session);
  const preserveUnreadable = useRef(!!initial.warning);
  const { project: p, tracks } = session;
  const [index, choose] = useState(0),
    [slot, select] = useState(0),
    [track, lane] = useState(0),
    [note, tune] = useState(60),
    [roll, expand] = useState(false),
    [chord, shape] = useState("Single"),
    [message, say] = useState(initial.warning),
    [peaks, plot] = useState<number[]>([]),
    [meter, setMeter] = useState<number[]>([]);
  const past = useRef<Revision[]>([]),
    future = useRef<Revision[]>([]),
    serial = useRef(0);
  const pattern = p.patterns[index] ?? p.patterns[0],
    pad = p.pads[slot];
  const sample = typeof pad.voice === "string" ? -1 : pad.voice.Sample;
  const source = sample >= 6 ? tracks[sample - 6] : null;
  const [defaults, setDefaults] = useState({
    length: 2,
    velocity: 0.8,
    offset: 0,
    probability: 1,
  });
  const [selected, focus] = useState(-1);
  // Lab and Studio share this editor, but Lab can change the pad and octave.
  useEffect(() => {
    focus(-1);
  }, [lab]);
  const hit = pattern.hits[selected];
  const fail = (e: unknown) => say(String(e));
  useEffect(() => {
    try {
      if (preserveUnreadable.current && session === initial.session) return;
      preserveUnreadable.current = false;
      localStorage.setItem(key, JSON.stringify(session));
    } catch {
      say("Storage full · edits are temporary");
    }
  }, [session, initial.session]);
  useEffect(() => {
    let active = true;
    plot([]);
    if (lab && sample >= 0)
      invoke<number[]>("waveform", { index: sample, track: source })
        .then((v) => {
          if (active) plot(v);
        })
        .catch((e) => {
          if (active) fail(e);
        });
    return () => {
      active = false;
    };
  }, [lab, sample, source]);
  useEffect(() => {
    const timer = setInterval(async () => {
      const s = await invoke<Status | null>("status").catch(() => null);
      setMeter(s?.id === 0 && !s.ended ? s.bands : []);
    }, 90);
    return () => clearInterval(timer);
  }, []);
  function edit(project: Project, ids = tracks) {
    if (preserveUnreadable.current) say("");
    past.current = [...past.current.slice(-49), { session, index }];
    future.current = [];
    commit({ project, tracks: ids });
  }
  function travel(from: Revision[], to: Revision[]) {
    const next = from.pop();
    if (next) {
      to.push({ session, index });
      choose(next.index);
      focus(-1);
      commit(next.session);
    }
  }
  function change(part: Partial<Pattern>) {
    edit({
      ...p,
      patterns: p.patterns.map((a, i) => (i === index ? { ...a, ...part } : a)),
    });
  }
  function update(part: Partial<Pad>, ids = tracks) {
    edit(
      {
        ...p,
        pads: p.pads.map((a, i) => (i === slot ? { ...a, ...part } : a)),
      },
      ids,
    );
  }
  function toggle(row: number, step: number, n: number) {
    const match = (h: Hit) =>
      h.track === row && h.step === step && (!roll || h.note === n);
    const old = pattern.hits.findIndex(match);
    lane(row);
    if (old !== -1) {
      change({ hits: pattern.hits.filter((h) => !match(h)) });
      focus(-1);
      return;
    }
    const intervals =
      chord === "Single" ? [0] : [0, chord === "Minor" ? 3 : 4, 7];
    const voice = roll
      ? slot
      : (pattern.hits.find((h) => h.track === row)?.pad ?? row);
    const add = intervals
      .filter(
        (i) =>
          n + i <= 127 &&
          !pattern.hits.some(
            (h) =>
              h.track === row &&
              h.step === step &&
              h.note === n + i &&
              h.pad === voice,
          ),
      )
      .map((i) => ({ ...defaults, step, track: row, pad: voice, note: n + i }));
    select(voice);
    focus(pattern.hits.length);
    change({ hits: [...pattern.hits, ...add] });
  }
  function parameter(k: keyof typeof defaults, value: number) {
    setDefaults({ ...defaults, [k]: value });
    if (hit)
      change({
        hits: pattern.hits.map((h, i) =>
          i === selected ? { ...h, [k]: value } : h,
        ),
      });
  }
  async function render(project: Project, exporting = false) {
    const token = ++serial.current;
    say(exporting ? "Exporting…" : "Rendering…");
    let ticket = null;
    try {
      if (!exporting) ticket = await invoke<number>("studio_ticket");
    } catch (e) {
      fail(e);
      return;
    }
    if (token !== serial.current) return;
    invoke<string>("studio", { project, tracks, volume, ticket })
      .then((msg) => {
        if (token === serial.current) say(msg);
      })
      .catch((e) => {
        if (token === serial.current) fail(e);
      });
  }
  function audition(i: number) {
    select(i);
    render({
      ...p,
      pads: [p.pads[i]],
      patterns: [
        {
          steps: 16,
          hits: [
            {
              track: 0,
              pad: 0,
              step: 0,
              note,
              length: 14,
              velocity: 0.85,
              offset: 0,
              probability: 1,
            },
          ],
        },
      ],
      arrangement: [0],
    });
  }
  function save() {
    try {
      localStorage.setItem(key + ".saved", JSON.stringify(session));
      say("Snapshot saved on this device");
    } catch (e) {
      fail(e);
    }
  }
  const [pending, confirm] = useState<boolean | null>(null);
  function load(saved: boolean) {
    confirm(null);
    let s = fresh();
    if (saved) {
      try {
        const raw = localStorage.getItem(key + ".saved");
        if (raw === null) return say("No snapshot saved yet");
        s = readSession(raw);
      } catch {
        return say(
          "Could not read the snapshot. Your current edits are unchanged.",
        );
      }
    }
    say("");
    choose(0);
    focus(-1);
    edit(s.project, s.tracks);
  }
  return (
    <section className="studio">
      <div className="rack">
        <strong>{lab ? "Sound Lab" : "Studio"}</strong>
        <input
          aria-label="Project name"
          value={p.name}
          onChange={(e) => edit({ ...p, name: e.target.value })}
        />
        <button
          title="Undo"
          disabled={!past.current.length}
          onClick={() => travel(past.current, future.current)}
        >
          <Undo2 />
        </button>
        <button
          title="Redo"
          disabled={!future.current.length}
          onClick={() => travel(future.current, past.current)}
        >
          <Redo2 />
        </button>
        <button onClick={save}>Save snapshot</button>
        <button onClick={() => confirm(true)}>Load</button>
        <button onClick={() => confirm(false)}>Original</button>
        {pending !== null && (
          <div role="alert">
            Replace current edits with {pending ? "snapshot" : "original"}?{" "}
            <button onClick={() => load(pending)}>Replace</button>
            <button onClick={() => confirm(null)}>Cancel</button>
          </div>
        )}
        <span className="vu">
          {range(32).map((i) => (
            <i key={i} style={{ height: 2 + 26 * (meter[i] ?? 0) }} />
          ))}
        </span>
        <button onClick={() => render({ ...p, arrangement: [index] })}>
          Pattern
        </button>
        <button className="hit" onClick={() => render(p)}>
          <Play />
          Song
        </button>
        <button
          title="Stop"
          onClick={() => {
            serial.current++;
            say("");
            invoke("studio_stop").catch(fail);
          }}
        >
          <Square />
        </button>
        <button onClick={() => render(p, true)}>
          <Download />
          WAV
        </button>
      </div>
      {message && <output>{message}</output>}
      {lab ? (
        <div className="labGrid">
          <div>
            <div className="rack">
              <small>01 / SAMPLE BANK</small>
              {slider("Pitch · " + pitch(note), note, 0, 127, 1, tune)}
            </div>
            <div className="padGrid">
              {p.pads.map((v, i) => (
                <button
                  key={i}
                  className={slot === i ? "hit" : ""}
                  onClick={() => audition(i)}
                >
                  <small>{String(i + 1).padStart(2, "0")}</small>
                  {padName(v)}
                </button>
              ))}
            </div>
            <p>
              Tap to audition · local sources use the first 30 seconds or 1.44
              million frames.
            </p>
          </div>
          <div>
            <div className="rack">
              <small>02 / PAD {slot + 1}</small>
              <select
                aria-label="Source"
                value={
                  sample < 0
                    ? String(pad.voice)
                    : sample < 6
                      ? "s" + sample
                      : "t" + source
                }
                onChange={(e) => {
                  const v = e.target.value;
                  if (v.startsWith("t"))
                    update(
                      { voice: { Sample: 6 + slot } },
                      tracks.map((id, i) => (i === slot ? +v.slice(1) : id)),
                    );
                  else
                    update({
                      voice: v.startsWith("s") ? { Sample: +v.slice(1) } : v,
                    });
                }}
              >
                {sounds.map((s, i) => (
                  <option value={"s" + i} key={s}>
                    {s}
                  </option>
                ))}
                {synth.map((s) => (
                  <option key={s}>{s}</option>
                ))}
                {sample >= 6 && !library.some((t) => t.id === source) && (
                  <option value={"t" + source} disabled>
                    Missing local sample
                  </option>
                )}
                <optgroup label="Local library">
                  {library.map((t) => (
                    <option key={t.id} value={"t" + t.id}>
                      {t.title}
                    </option>
                  ))}
                </optgroup>
              </select>
              <button className="hit" onClick={() => audition(slot)}>
                Audition
              </button>
            </div>
            {sample >= 0 && (
              <>
                <div className="scope">
                  {peaks.map((v, i) => (
                    <i
                      key={i}
                      style={{
                        height: Math.min(100, 2 + 100 * v) + "%",
                        opacity:
                          i / peaks.length < pad.trim[0] ||
                          i / peaks.length >= pad.trim[1]
                            ? 0.18
                            : 1,
                      }}
                    />
                  ))}
                </div>
                <div className="rack">
                  {slider(
                    "In",
                    pad.trim[0],
                    0,
                    pad.trim[1] - 0.001,
                    0.001,
                    (x) => update({ trim: [x, pad.trim[1]] }),
                  )}
                  {slider(
                    "Out",
                    pad.trim[1],
                    pad.trim[0] + 0.001,
                    1,
                    0.001,
                    (x) => update({ trim: [pad.trim[0], x] }),
                  )}
                  {(["reverse", "normalize"] as const).map((k) => (
                    <button
                      key={k}
                      className={pad[k] ? "hit" : ""}
                      onClick={() => update({ [k]: !pad[k] })}
                    >
                      {k}
                    </button>
                  ))}
                </div>
              </>
            )}
            <div className="knobs">
              {(
                [
                  ["gain", 0, 2],
                  ["pan", -1, 1],
                  ["attack", 0, 8],
                  ["release", 0, 10],
                  ["cutoff", 20, 20000],
                  ["drive", 0, 10],
                  ["delay", 0, 1],
                  ["reverb", 0, 1],
                  ["stretch", 0.125, 16],
                ] as const
              ).map(([k, min, max]) =>
                k === "stretch" && sample < 0
                  ? null
                  : slider(
                      k,
                      pad[k],
                      min,
                      max,
                      k === "cutoff" ? 1 : 0.001,
                      (v) => update({ [k]: v }),
                    ),
              )}
            </div>
          </div>
        </div>
      ) : (
        <>
          <div className="rack">
            <small>01 / SEQUENCER</small>
            {slider("BPM", p.bpm, 30, 300, 1, (bpm) => edit({ ...p, bpm }))}
            {slider("Swing", p.swing, 0, 0.45, 0.01, (swing) =>
              edit({ ...p, swing }),
            )}
            <select
              aria-label="Steps"
              value={pattern.steps}
              onChange={(e) => {
                const steps = +e.target.value;
                focus(-1);
                change({
                  steps,
                  hits: pattern.hits.filter((h) => h.step < steps),
                });
              }}
            >
              {[16, 32, 64].map((n) => (
                <option key={n} value={n}>
                  {n} steps
                </option>
              ))}
            </select>
            <button
              onClick={() => {
                focus(-1);
                expand(!roll);
              }}
            >
              {roll ? "Drums" : "Piano roll"}
            </button>
            <select
              aria-label="Track"
              value={track}
              onChange={(e) => {
                focus(-1);
                lane(+e.target.value);
              }}
            >
              {range(8).map((i) => (
                <option key={i} value={i}>
                  Track {i + 1}
                </option>
              ))}
            </select>
            <select
              aria-label="Pad"
              value={slot}
              onChange={(e) => {
                focus(-1);
                select(+e.target.value);
              }}
            >
              {p.pads.map((v, i) => (
                <option key={i} value={i}>
                  {i + 1} · {padName(v)}
                </option>
              ))}
            </select>
            <select
              aria-label="Chord"
              value={chord}
              onChange={(e) => shape(e.target.value)}
            >
              {["Single", "Minor", "Major"].map((c) => (
                <option key={c}>{c}</option>
              ))}
            </select>
            {slider(pitch(note), note, 0, 127, 1, (v) => {
              focus(-1);
              tune(v);
            })}
          </div>
          <div className="matrix">
            {range(roll ? 12 : 8).map((i) => {
              const row = roll ? track : i,
                n = roll
                  ? Math.min(116, Math.floor(note / 12) * 12) + 11 - i
                  : note;
              const name = roll
                ? pitch(n)
                : padName(
                    p.pads[
                      pattern.hits.find((h) => h.track === row)?.pad ?? row
                    ],
                  );
              return (
                <div className="lane" key={i}>
                  <button
                    onClick={() => {
                      focus(-1);
                      lane(row);
                      if (roll) tune(n);
                      else
                        select(
                          pattern.hits.find((h) => h.track === row)?.pad ?? row,
                        );
                    }}
                  >
                    {name}
                  </button>
                  {range(pattern.steps).map((j) => {
                    const k = pattern.hits.findIndex(
                      (h) =>
                        h.track === row &&
                        h.step === j &&
                        (!roll || h.note === n),
                    );
                    return (
                      <button
                        key={j}
                        title={name + " " + (j + 1)}
                        className={k >= 0 ? "hit" : ""}
                        aria-pressed={k >= 0}
                        data-selected={k >= 0 && selected === k}
                        onContextMenu={(e) => {
                          e.preventDefault();
                          focus(k);
                          if (k >= 0) {
                            lane(row);
                            select(pattern.hits[k].pad);
                          }
                        }}
                        onClick={() => toggle(row, j, n)}
                      />
                    );
                  })}
                </div>
              );
            })}
          </div>
          <div className="rack">
            <small>
              {hit
                ? "STEP " + (hit.step + 1) + " · " + pitch(hit.note)
                : "NEW NOTES"}
            </small>
            {hit &&
              slider("MIDI", hit.note, 0, 127, 1, (v) => {
                if (
                  pattern.hits.some(
                    (h, i) =>
                      i !== selected &&
                      h.track === hit.track &&
                      h.pad === hit.pad &&
                      h.step === hit.step &&
                      h.note === v,
                  )
                ) {
                  say("That pitch already exists on this pad and step.");
                  return;
                }
                if (roll) tune(v);
                say("");
                change({
                  hits: pattern.hits.map((h, i) =>
                    i === selected ? { ...h, note: v } : h,
                  ),
                });
              })}
            {(["velocity", "probability", "offset", "length"] as const).map(
              (k) =>
                slider(
                  k,
                  (hit ?? defaults)[k],
                  k === "offset" ? -0.5 : k === "length" ? 0.01 : 0,
                  k === "offset" ? 0.5 : k === "length" ? 64 : 1,
                  0.01,
                  (x) => parameter(k, x),
                ),
            )}
            <button onClick={() => focus(-1)}>Deselect</button>
          </div>
          <p>
            Click to add or remove · right-click a note to edit · piano roll
            uses the selected pad.
          </p>
          <div className="rack">
            <small>02 / ARRANGEMENT</small>
            <select
              aria-label="Pattern"
              value={index}
              onChange={(e) => {
                choose(+e.target.value);
                focus(-1);
              }}
            >
              {p.patterns.map((_, i) => (
                <option key={i} value={i}>
                  Pattern {i + 1}
                </option>
              ))}
            </select>
            <button
              onClick={() => {
                choose(p.patterns.length);
                focus(-1);
                edit({ ...p, patterns: [...p.patterns, pattern] });
              }}
            >
              Duplicate
            </button>
            <button
              onClick={() => {
                focus(-1);
                change({ hits: [] });
              }}
            >
              Clear notes
            </button>
            <button
              onClick={() =>
                edit({ ...p, arrangement: [...p.arrangement, index] })
              }
            >
              + Append
            </button>
          </div>
          <div className="chain">
            {p.arrangement.map((v, i) => (
              <button
                key={i}
                className={v === index ? "hit" : ""}
                onClick={() => {
                  choose(v);
                  focus(-1);
                }}
                title="Right-click to remove"
                onContextMenu={(e) => {
                  e.preventDefault();
                  if (p.arrangement.length > 1)
                    edit({
                      ...p,
                      arrangement: p.arrangement.filter((_, j) => j !== i),
                    });
                }}
              >
                {String(v + 1).padStart(2, "0")}
              </button>
            ))}
          </div>
        </>
      )}
    </section>
  );
}
