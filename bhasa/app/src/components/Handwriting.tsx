import { type PointerEvent, useCallback, useEffect, useRef, useState } from "react";
import { callAuthed } from "../lib/api";
import { sessionId } from "../lib/lesson";
import type { HostConnection } from "../lib/storage";
import { parseSvgStroke, validateGuidedStroke } from "../lib/strokes";
import { DharmaSyncPanel, type DharmaTask } from "./StudyContext";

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
  filterItemIds,
  unitTitle,
  autoOpen = false,
  dharmaTaskId,
  dharmaTaskTitle,
  soulTreeNode,
  alreadyCheckedIn = false,
  onDharmaCheckedIn,
  onTaskLinked,
  onSessionSaved,
}: {
  conn: HostConnection;
  pack: string;
  onSaved: () => void;
  filterItemIds?: string[];
  unitTitle?: string;
  autoOpen?: boolean;
  dharmaTaskId?: number;
  dharmaTaskTitle?: string;
  soulTreeNode?: string | null;
  alreadyCheckedIn?: boolean;
  onDharmaCheckedIn?: (taskId: number) => void;
  onTaskLinked?: (task: DharmaTask) => void;
  onSessionSaved?: (sessionId: string) => void;
}) {
  const [createdTask, setCreatedTask] = useState<DharmaTask | null>(null);
  const [allItems, setAllItems] = useState<Character[]>([]);
  const [showAll, setShowAll] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [selected, setSelected] = useState(0);
  const autoOpenedRef = useRef(false);

  const open = useCallback(async () => {
    setBusy(true);
    try {
      const data = await callAuthed<{ items: Character[] }>(
        conn,
        "GET",
        `/api/bhasa/packs/${encodeURIComponent(pack)}`,
      );
      const glyphs = data.items.filter((i) => i.kind === "script" && i.payload.strokes?.length);
      setAllItems(glyphs);
      setSelected(0);
      setError(glyphs.length ? "" : "No handwriting samples in this language yet.");
    } catch {
      setError("Could not load handwriting. Check the host connection.");
    } finally {
      setBusy(false);
    }
  }, [conn, pack]);

  useEffect(() => {
    if (autoOpen && !autoOpenedRef.current && allItems.length === 0) {
      autoOpenedRef.current = true;
      void open();
    }
  }, [allItems.length, autoOpen, open]);

  const filterSet = filterItemIds?.length && !showAll ? new Set(filterItemIds) : null;
  const items = filterSet ? allItems.filter((i) => filterSet.has(i.item_id)) : allItems;
  const item = items[selected] ?? items[0];

  return (
    <section className="bhasa-card space-y-4 p-6" aria-label="Handwriting">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="bhasa-cap">Handwriting{unitTitle && !showAll ? ` · ${unitTitle}` : ""}</h2>
        {filterItemIds?.length && allItems.length > items.length && (
          <button
            type="button"
            className="bhasa-btn-ghost text-xs"
            onClick={() => {
              setShowAll((prev) => !prev);
              setSelected(0);
            }}
          >
            {showAll ? "Filter to unit" : `Show all (${allItems.length})`}
          </button>
        )}
      </div>
      {error && <p role="alert">{error}</p>}
      {!item ? (
        <button className="bhasa-btn-ghost" type="button" disabled={busy} onClick={() => void open()}>
          {busy ? "Loading…" : "Practice handwriting"}
        </button>
      ) : (
        <>
          <label className="block text-sm">
            Character
            <select
              className="bhasa-input mt-1"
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
          <Pad
            key={item.item_id}
            item={item}
            conn={conn}
            pack={pack}
            busy={busy}
            setBusy={setBusy}
            onSaved={onSaved}
            unitTitle={unitTitle}
            dharmaTaskId={dharmaTaskId ?? createdTask?.id}
            dharmaTaskTitle={dharmaTaskTitle ?? createdTask?.title}
            soulTreeNode={soulTreeNode}
            alreadyCheckedIn={alreadyCheckedIn}
            onDharmaCheckedIn={onDharmaCheckedIn}
            onTaskLinked={(task) => {
              setCreatedTask(task);
              onTaskLinked?.(task);
              onSaved();
            }}
            onSessionSaved={onSessionSaved}
            hasNext={selected + 1 < items.length}
            onNext={() => setSelected((i) => (i + 1) % items.length)}
          />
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
  unitTitle,
  dharmaTaskId,
  dharmaTaskTitle,
  soulTreeNode,
  alreadyCheckedIn,
  onDharmaCheckedIn,
  onTaskLinked,
  onSessionSaved,
  hasNext,
  onNext,
}: {
  item: Character;
  conn: HostConnection;
  pack: string;
  busy: boolean;
  setBusy: (busy: boolean) => void;
  onSaved: () => void;
  unitTitle?: string;
  dharmaTaskId?: number;
  dharmaTaskTitle?: string;
  soulTreeNode?: string | null;
  alreadyCheckedIn?: boolean;
  onDharmaCheckedIn?: (taskId: number) => void;
  onTaskLinked?: (task: DharmaTask) => void;
  onSessionSaved?: (sessionId: string) => void;
  hasNext: boolean;
  onNext: () => void;
}) {
  const [lines, setLines] = useState<Point[][]>([]);
  const [live, setLive] = useState<Point[]>([]);
  const [rejectedLine, setRejectedLine] = useState<Point[] | null>(null);
  const [recallMode, setRecallMode] = useState(false);
  const [peekStroke, setPeekStroke] = useState(false);
  const rejectTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const active = useRef<number | null>(null);
  const [result, setResult] = useState("");
  const [passed, setPassed] = useState(false);
  const [failed, setFailed] = useState(false);
  const id = useRef("");
  const paths = item.payload.strokes;
  const activeGuidePath = paths[lines.length];
  const activeGuideStart = !recallMode && activeGuidePath ? parseSvgStroke(activeGuidePath)[0] : undefined;

  useEffect(() => {
    return () => {
      if (rejectTimer.current) clearTimeout(rejectTimer.current);
    };
  }, []);

  function cancel() {
    active.current = null;
    setLive([]);
  }
  function change(next: Point[][]) {
    setLines(next);
    setRejectedLine(null);
    setPeekStroke(false);
    setResult("");
    setPassed(false);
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
        dharma_task_id: dharmaTaskId,
        modality: "writing",
        attempts: [{ item_id: item.item_id, user_strokes: lines }],
      });
      const evaluation = data.results[0]?.stroke_evaluation;
      if (!evaluation) throw new Error();
      setResult(
        `${evaluation.correct ? "Correct" : "Try again"} · ${evaluation.score}/100 · ${evaluation.feedback}`,
      );
      setPassed(Boolean(evaluation.correct));
      setFailed(false);
      onSessionSaved?.(id.current);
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
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm">
          Trace <strong className="text-lg">{item.payload.glyph}</strong> ({item.payload.reading}) in order ·{" "}
          {lines.length} of {paths.length} strokes
        </p>
        <div className="flex flex-wrap gap-1.5">
          <button
            type="button"
            className="bhasa-btn-ghost text-xs"
            aria-pressed={recallMode}
            disabled={busy}
            onClick={() => {
              setRecallMode((prev) => !prev);
              setPeekStroke(false);
              setResult("");
            }}
          >
            {recallMode ? "Show guides" : "Recall (hide guides)"}
          </button>
          {recallMode && lines.length < paths.length && (
            <button
              type="button"
              className="bhasa-btn-ghost text-xs"
              disabled={busy}
              onClick={() => setPeekStroke(true)}
            >
              Peek next stroke
            </button>
          )}
        </div>
      </div>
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
          const drawn: Point[] = [...live, end];
          if (!drawn.some((p) => Math.hypot(p[0] - end[0], p[1] - end[1]) > 0.5)) {
            cancel();
            return;
          }
          const targetPath = paths[lines.length];
          if (!recallMode && targetPath) {
            const checkResult = validateGuidedStroke(drawn, targetPath);
            if (!checkResult.valid) {
              cancel();
              setRejectedLine(drawn);
              setResult(checkResult.feedback);
              if (rejectTimer.current) clearTimeout(rejectTimer.current);
              rejectTimer.current = setTimeout(() => setRejectedLine(null), 650);
              return;
            }
          }
          change([...lines, drawn]);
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
          {paths.map((d, i) => {
            if (recallMode && !(peekStroke && i === lines.length)) return null;
            return <path key={d} d={d} stroke={i === lines.length ? "#84b954" : "#d1d5db"} />;
          })}
          {activeGuideStart && (
            <circle cx={activeGuideStart[0]} cy={activeGuideStart[1]} r="3" fill="#84b954" />
          )}
          {rejectedLine && rejectedLine.length > 0 && (
            <polyline
              stroke="#f28b82"
              strokeWidth="3"
              strokeDasharray="3 2"
              points={rejectedLine.join(" ")}
            />
          )}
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
      <p role="status" className="text-sm">
        {result || "Follow the green stroke, then lift your pointer."}
      </p>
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
        {passed && hasNext && (
          <button type="button" className="bhasa-btn-ghost" onClick={onNext}>
            Next character →
          </button>
        )}
      </div>
      {result && !failed && (
        <DharmaSyncPanel
          conn={conn}
          pack={pack}
          sessionId={id.current}
          summary={`Handwriting · ${item.payload.glyph}${unitTitle ? ` (${unitTitle})` : ""}`}
          linkedTaskId={dharmaTaskId}
          linkedTaskTitle={dharmaTaskTitle}
          soulTreeNode={soulTreeNode}
          defaultTaskTitle={unitTitle ? `Practice ${unitTitle}` : undefined}
          alreadyCheckedIn={alreadyCheckedIn}
          onCheckedIn={(taskId) => {
            onDharmaCheckedIn?.(taskId);
            onSaved();
          }}
          onTaskLinked={onTaskLinked}
        />
      )}
    </>
  );
}
