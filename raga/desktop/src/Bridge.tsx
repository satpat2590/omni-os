import { useEffect, useRef, useState } from "react";
import { invoke } from "@tauri-apps/api/core";
import { Cable, Power, ExternalLink, RefreshCw } from "lucide-react";
import "./bridge.css";

const buttons = [
  ["play", "Play / Pause"],
  ["cue", "Hot cue 1"],
  ["sync", "Sync"],
  ["loop", "Loop 4"],
  ["exit", "Exit loop"],
  ["fx", "FX 1"],
] as const;
const knobs = [
  ["volume", "Level"],
  ["low", "Low"],
  ["mid", "Mid"],
  ["high", "High"],
  ["filter", "Filter"],
] as const;
type Key = (typeof buttons)[number][0] | (typeof knobs)[number][0] | "cross";
type Gesture = { side: number; control: Key; value: number };
type Reading = [boolean, number];

export function Bridge({ midi }: { midi: boolean }) {
  const name = midi ? "djay" : "VirtualDJ";
  const [ports, list] = useState<[string, string][]>([]),
    [port, pick] = useState(midi ? "" : "8080"),
    [consent, allow] = useState(false);
  const [epoch, set] = useState(0),
    [busy, wait] = useState(false),
    [message, say] = useState(""),
    [values, update] = useState<Record<string, number>>({}),
    [decks, read] = useState<Reading[]>([]);
  const [last, show] = useState("");
  const generation = useRef(0),
    queue = useRef<Gesture[]>([]),
    sending = useRef(false);
  function stop(
    reason = "Disconnected. Playback in the DJ application is independent.",
  ) {
    generation.current++;
    queue.current = [];
    sending.current = false;
    set(0);
    wait(false);
    allow(false);
    read([]);
    update({});
    show("");
    say(reason);
    void invoke("reset_stage");
  }
  async function scan() {
    try {
      const outputs = await invoke<[string, string][]>("bridge_ports");
      say("");
      list(outputs);
      pick(outputs.find(([id]) => id === "virtual")?.[0] ?? "");
    } catch (e) {
      say(String(e));
    }
  }
  useEffect(() => {
    if (midi) void scan();
    return () => {
      generation.current++;
      queue.current = [];
      void invoke("reset_stage");
    };
  }, [midi]);
  async function start() {
    const token = ++generation.current;
    wait(true);
    say("");
    try {
      const id = await invoke<number>("reset_stage");
      if (token !== generation.current) return;
      await invoke("bridge_connect", {
        epoch: id,
        destination: midi
          ? { kind: "midi", port }
          : { kind: "http", port: Number(port) },
        localFiles: consent,
      });
      if (token === generation.current) set(id);
    } catch (e) {
      if (token === generation.current) stop(String(e));
    } finally {
      if (token === generation.current) wait(false);
    }
  }
  useEffect(() => {
    if (!epoch || midi) return;
    const token = generation.current;
    let alive = true,
      handle = 0;
    async function poll() {
      try {
        const status = await Promise.all(
          [0, 1].map((side) =>
            invoke<Reading>("bridge_status", { side, epoch }),
          ),
        );
        if (alive && token === generation.current) {
          read(status);
          handle = window.setTimeout(poll, 1000);
        }
      } catch (e) {
        if (alive && token === generation.current) stop(String(e));
      }
    }
    void poll();
    return () => {
      alive = false;
      clearTimeout(handle);
    };
  }, [epoch, midi]);
  // Preserve button order and replace unsent slider changes with the latest value.
  async function send(side: number, control: Key, value = 127) {
    if (!epoch) return;
    const id = side + control;
    const continuous = !buttons.some(([key]) => key === control);
    if (continuous) {
      queue.current = queue.current.filter(
        (g) => g.side !== side || g.control !== control,
      );
    }
    if (queue.current.length >= 20) {
      say("Waiting for controller. Try again.");
      return;
    }
    if (continuous) update((old) => ({ ...old, [id]: value }));
    say("");
    queue.current.push({ side, control, value });
    if (sending.current) return;
    const token = generation.current;
    sending.current = true;
    try {
      while (queue.current.length && token === generation.current) {
        const gesture = queue.current.shift()!;
        await invoke("bridge_send", { epoch, gesture });
        if (token === generation.current)
          show(
            gesture.control === "cross"
              ? "Crossfader"
              : (gesture.side ? "B" : "A") + " · " + gesture.control,
          );
      }
    } catch (e) {
      if (token === generation.current) stop(String(e));
    } finally {
      if (token === generation.current) sending.current = false;
    }
  }
  const valid = midi
    ? !!port
    : Number.isInteger(+port) && +port >= 1024 && +port <= 65535;
  return (
    <div className="bridge">
      <div className="perfTop">
        <small>
          {epoch
            ? midi
              ? "MIDI OUTPUT OPEN"
              : "NETWORK CONTROL ONLINE"
            : "CONTROLLER OFF"}
          　/　{midi ? "MIDI OUT" : "127.0.0.1"}
        </small>
        <button
          onClick={() =>
            invoke("open_dj", { app: midi ? "djay" : "virtualdj" }).catch((e) =>
              say(String(e)),
            )
          }
        >
          Open {name} <ExternalLink />
        </button>
        {epoch ? (
          <button onClick={() => stop()}>
            <Power />
            Disconnect
          </button>
        ) : (
          <>
            {midi ? (
              <>
                <select
                  disabled={busy}
                  value={port}
                  aria-label="MIDI output"
                  onChange={(e) => pick(e.target.value)}
                >
                  <option value="">Choose MIDI output</option>
                  {ports.map(([id, title]) => (
                    <option key={id} value={id}>
                      {title}
                    </option>
                  ))}
                </select>
                <button
                  disabled={busy}
                  title="Scan MIDI outputs"
                  onClick={scan}
                >
                  <RefreshCw />
                </button>
              </>
            ) : (
              <label>
                Port{" "}
                <input
                  aria-label="Local port"
                  type="number"
                  min="1024"
                  max="65535"
                  disabled={busy}
                  value={port}
                  onChange={(e) => pick(e.target.value)}
                />
              </label>
            )}
            <button
              className="hit"
              disabled={busy || !consent || !valid}
              onClick={start}
            >
              <Cable />
              {busy ? "Connecting…" : "Connect"}
            </button>
          </>
        )}
      </div>
      <div className="instructions">
        {midi ? (
          <p>
            Connect Raga, then choose its MIDI source in djay Pro and use MIDI
            Learn. Move one control at a time. The values below show what you
            send, not the app’s mixer settings.
          </p>
        ) : (
          <p>
            Enable Network Control in VirtualDJ Pro, choose the same local port
            and load your tracks there. Play state and BPM come from the decks.
            Knobs show outgoing values.
          </p>
        )}
        {!epoch && (
          <label>
            <input
              type="checkbox"
              disabled={busy}
              checked={consent}
              onChange={(e) => allow(e.target.checked)}
            />
            I’m using local files only. Disconnect before loading streaming
            tracks.
          </label>
        )}
        <output role="status">{message || last}</output>
      </div>
      <div className="console">
        {[0, 1].map((side) => (
          <div className={"remoteDeck side" + side} key={side}>
            <div className="perfTop">
              <strong>Deck {side ? "B" : "A"}</strong>
              <small>
                {midi
                  ? "CHANNEL " + (side + 1)
                  : decks[side]
                    ? (decks[side][0] ? "PLAYING" : "STOPPED") +
                      " / " +
                      (decks[side][1] || "—") +
                      " BPM"
                    : "AWAITING DECK"}
              </small>
            </div>
            <div className="dials">
              {knobs.map(([key, label], i) => {
                const value = values[side + key];
                return (
                  <label key={key}>
                    {label}
                    <span
                      className="dial"
                      style={
                        {
                          "--angle": -135 + (270 * (value ?? 64)) / 127 + "deg",
                        } as React.CSSProperties
                      }
                    />
                    <input
                      type="range"
                      min="0"
                      max="127"
                      aria-label={label + " " + (side ? "B" : "A")}
                      disabled={!epoch}
                      value={value ?? 64}
                      onChange={(e) => send(side, key, +e.target.value)}
                    />
                    <span>
                      {midi ? "CC " + (16 + i) + " · " : ""}
                      {value ?? "—"}
                    </span>
                  </label>
                );
              })}
            </div>
            <div className="actions">
              {buttons.map(([key, label], i) => (
                <button
                  key={key}
                  disabled={!epoch}
                  onClick={() => send(side, key)}
                >
                  {label}
                  {midi && <span>N{36 + i}</span>}
                </button>
              ))}
            </div>
          </div>
        ))}
        <div className="blend">
          <span>A</span>
          <input
            disabled={!epoch}
            aria-label="External crossfader"
            type="range"
            min="0"
            max="127"
            value={values["0cross"] ?? 64}
            onChange={(e) => send(0, "cross", +e.target.value)}
          />
          <span>B</span>
          <button disabled={!epoch} onClick={() => send(0, "cross", 64)}>
            Center
          </button>
          {midi && <span>CH 1 · CC 21</span>}
        </div>
      </div>
      <p>
        For Spotify Premium, use the partner’s own mixer online for private
        practice. Raga receives no audio. Opening an unavailable app takes you
        to its official website.
      </p>
    </div>
  );
}
