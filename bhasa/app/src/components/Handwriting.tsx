import { type PointerEvent, useRef, useState } from "react";
import { callAuthed } from "../lib/api";
import { sessionId } from "../lib/lesson";
import type { HostConnection } from "../lib/storage";

type Point = [number, number];
interface Character {
  item_id: string;
  kind: string;
  payload: { glyph: string; reading: string; strokes: string[] };
}
interface Grading {
  results: { stroke_evaluation: { correct: boolean; score: number; feedback: string } }[];
}
export function pointAt(e: PointerEvent<SVGSVGElement>): Point {
  const { left, top, width, height } = e.currentTarget.getBoundingClientRect();
  const scale = 100 / Math.min(width, height);
  return [(e.clientX - left - width / 2) * scale + 50, (e.clientY - top - height / 2) * scale + 50];
}
export function Handwriting({
  conn,
  pack,
  onSaved,
}: {
  conn: HostConnection;
  pack: string;
  onSaved: () => void;
}) {
  const [items, setItems] = useState<Character[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [selected, setSelected] = useState(0);
  async function open() {
    setBusy(true);
    try {
      const data = await callAuthed<{ items: Character[] }>(
        conn,
        "GET",
        `/api/bhasa/packs/${encodeURIComponent(pack)}`,
      );
      const glyphs = data.items.filter((i) => i.kind === "script" && i.payload.strokes?.length);
      setItems(glyphs);
      setError(glyphs.length ? "" : "No handwriting samples in this pack.");
    } catch {
      setError("Could not load handwriting. Check the host connection.");
    } finally {
      setBusy(false);
    }
  }
  const item = items[selected];
  return (
    <section className="bhasa-card p-6 space-y-4" aria-label="Handwriting">
      <h2 className="bhasa-cap">Handwriting</h2>
      {error && <p role="alert">{error}</p>}
      {!item ? (
        <button className="bhasa-btn-ghost" type="button" disabled={busy} onClick={() => void open()}>
          Practice handwriting
        </button>
      ) : (
        <>
          <label>
            Character
            <select
              className="bhasa-input"
              value={selected}
              disabled={busy}
              onChange={(e) => setSelected(Number(e.target.value))}
            >
              {items.map((c, i) => (
                <option value={i} key={c.item_id}>
                  {c.payload.glyph} · {c.payload.reading}
                </option>
              ))}
            </select>
          </label>
          <Pad key={item.item_id} {...{ item, conn, pack, busy, setBusy, onSaved }} />
        </>
      )}
    </section>
  );
}
function Pad({
  item,
  conn,
  pack,
  busy,
  setBusy,
  onSaved,
}: {
  item: Character;
  conn: HostConnection;
  pack: string;
  busy: boolean;
  setBusy: (busy: boolean) => void;
  onSaved: () => void;
}) {
  const [lines, setLines] = useState<Point[][]>([]);
  const [live, setLive] = useState<Point[]>([]);
  const active = useRef<number | null>(null);
  const [result, setResult] = useState("");
  const [failed, setFailed] = useState(false);
  const id = useRef("");
  const paths = item.payload.strokes;
  function cancel() {
    active.current = null;
    setLive([]);
  }
  function change(next: Point[][]) {
    setLines(next);
    setResult("");
    setFailed(false);
    id.current = "";
    cancel();
  }
  async function check() {
    setBusy(true);
    try {
      id.current ||= sessionId();
      const data = await callAuthed<Grading>(conn, "POST", "/api/bhasa/sessions", {
        session_id: id.current,
        pack_id: pack,
        modality: "writing",
        attempts: [{ item_id: item.item_id, user_strokes: lines }],
      });
      const evaluation = data.results[0]?.stroke_evaluation;
      if (!evaluation) throw new Error();
      setResult(
        `${evaluation.correct ? "Correct" : "Try again"} · ${evaluation.score}/100 · ${evaluation.feedback}`,
      );
      setFailed(false);
      onSaved();
    } catch {
      setFailed(true);
      setResult("Could not confirm the save. Retry with this drawing.");
    } finally {
      setBusy(false);
    }
  }
  const locked = busy || (!!result && !failed);
  return (
    <>
      <p>
        Trace {item.payload.glyph} in order · {lines.length} of {paths.length} strokes
      </p>
      <svg
        className="mx-auto block w-full max-w-sm rounded-xl bg-white"
        viewBox="0 0 100 100"
        style={{ touchAction: "none", cursor: "crosshair" }}
        role="img"
        aria-label={`Trace ${item.payload.glyph} with a pointer`}
        onPointerDown={(e) => {
          if (locked || e.button !== 0 || active.current !== null) return;
          e.currentTarget.setPointerCapture(e.pointerId);
          active.current = e.pointerId;
          setLive([pointAt(e)]);
        }}
        onPointerMove={(e) => {
          if (active.current !== e.pointerId) return;
          const point = pointAt(e);
          setLive((old) => (old.length < 512 ? [...old, point] : old));
        }}
        onPointerUp={(e) => {
          if (active.current !== e.pointerId) return;
          const end = pointAt(e);
          if (live.some((p) => Math.hypot(p[0] - end[0], p[1] - end[1]) > 0.5))
            change([...lines, [...live, end]]);
          else cancel();
        }}
        onPointerCancel={(e) => {
          if (active.current === e.pointerId) cancel();
        }}
        onLostPointerCapture={(e) => {
          if (active.current === e.pointerId) cancel();
        }}
      >
        <title>Trace the highlighted stroke, then lift your pointer</title>
        <path d="M50 0 V100 M0 50 H100" stroke="#d1d5db" strokeWidth=".4" strokeDasharray="2 2" />
        <g fill="none" strokeLinecap="round" strokeLinejoin="round" strokeWidth="4">
          {paths.map((d, i) => (
            <path key={d} d={d} stroke={i === lines.length ? "#84b954" : "#d1d5db"} />
          ))}
          {[...lines, live].map(
            (line, i) =>
              line.length > 0 && (
                <polyline
                  // biome-ignore lint/suspicious/noArrayIndexKey: stroke order is the identity and only the last stroke can be removed.
                  key={`${i}-${line[0]}`}
                  stroke="#172e41"
                  strokeWidth="2.5"
                  points={line.join(" ")}
                />
              ),
          )}
        </g>
      </svg>
      <p role="status">{result || "Follow the green stroke, then lift your pointer."}</p>
      <div className="flex flex-wrap gap-2">
        <button
          type="button"
          className="bhasa-btn-ghost"
          disabled={busy || !lines.length}
          onClick={() => change(lines.slice(0, -1))}
        >
          Undo
        </button>
        <button type="button" className="bhasa-btn-ghost" disabled={busy} onClick={() => change([])}>
          Clear
        </button>
        {conn.permissions.includes("confirm") ? (
          <button
            type="button"
            className="bhasa-btn-primary"
            disabled={locked || !lines.length || !!live.length}
            onClick={() => void check()}
          >
            {busy ? "Checking…" : failed ? "Retry save" : "Check strokes"}
          </button>
        ) : (
          <p>Pair with confirm access to check strokes.</p>
        )}
      </div>
    </>
  );
}
