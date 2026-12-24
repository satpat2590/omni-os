import { Channel, invoke } from "@tauri-apps/api/core";
import { useEffect, useRef, useState } from "react";
import { Mic, Play, Square, X } from "lucide-react";
import {
  barName,
  instruments,
  MAX_PATTERNS,
  patch,
  pitch,
  withPatch,
  type Score,
} from "./score";
import { applyTake, transcribe, type Take } from "./voice";
import { Player } from "./producerAudio";

export function VoiceTake({
  s,
  lane,
  bar,
  volume,
  close,
  apply,
}: {
  s: Score;
  lane: number;
  bar: number;
  volume: number;
  close: () => void;
  apply: (score: Score, key: number) => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null),
    active = useRef(""),
    player = useRef<Player | null>(null);
  const [listening, listen] = useState(false),
    [playing, play] = useState(false),
    [message, say] = useState(""),
    [take, set] = useState<Take>(),
    [instrument, select] = useState(patch(s, lane)),
    [reading, read] = useState([0, 0, 0]),
    [replace, overwrite] = useState(false);
  const notes = take?.notes.flat() ?? [],
    count = take?.notes.length ?? 0;
  const span =
    count > 1 ? barName(bar) + "–" + barName(bar + count - 1) : barName(bar);
  function silence() {
    player.current?.close();
    player.current = null;
    play(false);
  }
  function finish() {
    if (active.current)
      void invoke("stop_voice", { id: active.current }).catch((e) =>
        say(String(e)),
      );
  }
  useEffect(() => {
    dialog.current?.showModal();
    return () => {
      finish();
      active.current = "";
      player.current?.close();
    };
  }, []);
  async function capture() {
    if (active.current) return;
    silence();
    set(undefined);
    say("");
    read([0, 0, 0]);
    const id = Array.from(crypto.getRandomValues(new Uint32Array(4))).join("-");
    active.current = id;
    listen(true);
    try {
      const meter = new Channel<[number, number]>(([key, level]) => {
        if (active.current === id) read((old) => [key, level, old[2] + 0.06]);
        else void invoke("stop_voice", { id }).catch(() => {});
      });
      const frames = await invoke<number[]>("listen_voice", { id, meter });
      if (active.current !== id) return;
      const result = transcribe(frames, s, lane, bar);
      if (result.notes.length) set(result);
      else
        say(
          "No steady pitch detected. Move closer and hold each note a little longer.",
        );
    } catch (e) {
      if (active.current === id) say(String(e));
    } finally {
      if (active.current === id) {
        active.current = "";
        listen(false);
      }
    }
  }
  async function preview() {
    if (!take) return;
    if (player.current) {
      silence();
      return;
    }
    try {
      const solo = {
        ...withPatch(s, lane, instrument),
        patterns: take.notes,
        muted: s.muted.map(() => false),
      };
      const audio = new Player(() => solo, volume);
      player.current = audio;
      play(true);
      await audio.resume();
      if (player.current === audio)
        audio.start(
          take.notes.map((_, i) => i),
          () => {},
          silence,
        );
    } catch (e) {
      silence();
      say(String(e));
    }
  }
  return (
    <dialog
      ref={dialog}
      role="dialog"
      aria-labelledby="take-title"
      className="voiceTake"
      onCancel={close}
    >
      <div className="prLine">
        <strong id="take-title">Voice to notes</strong>
        <button aria-label="Close voice take" onClick={close}>
          <X />
        </button>
      </div>
      <p>
        Hum or sing one note at a time. Start on your first beat. Raga fits up
        to {Math.min(4, MAX_PATTERNS - bar)}{" "}
        {bar === MAX_PATTERNS - 1 ? "bar" : "bars"} to {s.bpm} BPM and trims
        leading silence.
      </p>
      <div className="prLine">
        <label>
          Channel {lane + 1}
          <select
            aria-label="Voice instrument"
            value={instrument}
            onChange={(e) => {
              silence();
              select(+e.target.value);
            }}
          >
            {instruments.map((name, i) => (
              <option key={name} value={i}>
                {name}
              </option>
            ))}
          </select>
        </label>
        <small>Pattern {span}</small>
      </div>
      <div className="takeView">
        {listening ? (
          <>
            <b>{reading[0] ? pitch(reading[0]) : "—"}</b>
            <meter aria-label="Input level" value={reading[1]} max={1} />
            <small>
              {reading[2]
                ? reading[2].toFixed(1) + " / 15 s"
                : "Opening microphone…"}
            </small>
          </>
        ) : take ? (
          <div className="takeBars">
            {take.notes.map((part, i) => (
              <div key={i}>
                <small>{barName(bar + i)}</small>
                {part.map((n) => (
                  <i
                    key={n.step}
                    title={pitch(n.key)}
                    style={{
                      left: n.step * 6.25 + "%",
                      width: n.len * 6.25 + "%",
                      bottom: (n.key - 36) * 1.55 + 6 + "%",
                    }}
                  />
                ))}
              </div>
            ))}
          </div>
        ) : (
          <>
            <Mic />
            <span>Audio stays on this device. Only notes are kept.</span>
          </>
        )}
      </div>
      <output role="status">
        {message || (take ? notes.map((n) => pitch(n.key)).join("  ") : "")}
      </output>
      {take?.clipped && (
        <p>
          Only the first {count} bar(s) fit. The rest of this take will be left
          out.
        </p>
      )}
      {take && (
        <label>
          <input
            type="checkbox"
            checked={replace}
            onChange={(e) => overwrite(e.target.checked)}
          />
          Replace this channel in {span} instead of layering notes
        </label>
      )}
      <div className="prLine actionsTake">
        {listening ? (
          <button onClick={finish}>
            <Square />
            Finish take
          </button>
        ) : (
          <button onClick={capture}>
            <Mic />
            {take ? "Retake" : "Start microphone"}
          </button>
        )}
        {take && (
          <>
            <button onClick={preview}>
              {playing ? (
                <>
                  <Square />
                  Stop
                </>
              ) : (
                <>
                  <Play />
                  Preview
                </>
              )}
            </button>
            <button
              className="prPlay"
              onClick={() =>
                apply(
                  applyTake(
                    withPatch(s, lane, instrument),
                    take,
                    lane,
                    bar,
                    replace,
                  ),
                  notes[0].key,
                )
              }
            >
              Add to {span}
            </button>
          </>
        )}
      </div>
    </dialog>
  );
}
