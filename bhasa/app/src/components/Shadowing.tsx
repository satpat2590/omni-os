import { CheckCircle2, Mic, Play, Volume2 } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { callAuthed } from "../lib/api";
import { sessionId } from "../lib/lesson";
import { loadPackAudio } from "../lib/packAudio";
import { listenDetailed, type PitchComparison, playPitchMelody } from "../lib/pitch";
import type { HostConnection } from "../lib/storage";
import { DharmaSyncPanel, type DharmaTask } from "./StudyContext";

interface Clip {
  item_id: string;
  kind: string;
  asset_url: string;
  payload: {
    text: string;
    reading: string;
    translation: string;
    duration_ms: number;
    pitch_contour: number[];
    accepted?: string[];
  };
}

function contourPoints(values: number[], width: number, height: number): string {
  if (!values.length) return "";
  const padX = 12;
  const padY = 10;
  const innerW = width - padX * 2;
  const innerH = height - padY * 2;
  return values
    .map((v, i) => {
      const x = values.length === 1 ? width / 2 : padX + (i * innerW) / (values.length - 1);
      const clamped = Math.max(0, Math.min(1, v));
      const y = padY + (1 - clamped) * innerH;
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    })
    .join(" ");
}

export function Shadowing({
  conn,
  pack,
  filterItemIds,
  unitTitle,
  dharmaTaskId,
  dharmaTaskTitle,
  soulTreeNode,
  alreadyCheckedIn = false,
  onDharmaCheckedIn,
  onTaskLinked,
  onSessionSaved,
  onSaved,
  autoOpen = false,
}: {
  conn: HostConnection;
  pack: string;
  filterItemIds?: string[];
  unitTitle?: string;
  dharmaTaskId?: number;
  dharmaTaskTitle?: string;
  soulTreeNode?: string | null;
  alreadyCheckedIn?: boolean;
  onDharmaCheckedIn?: (taskId: number) => void;
  onTaskLinked?: (task: DharmaTask) => void;
  onSessionSaved?: (sessionId: string) => void;
  onSaved?: () => void;
  autoOpen?: boolean;
}) {
  const [allClips, setAllClips] = useState<Clip[]>([]);
  const [index, setIndex] = useState(0);
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const [recording, setRecording] = useState(false);
  const [micLevel, setMicLevel] = useState(0);
  const [progress, setProgress] = useState(0);
  const [comparison, setComparison] = useState<PitchComparison | null>(null);
  const [savedClipIds, setSavedClipIds] = useState<Record<string, boolean>>({});
  const [lastSessionId, setLastSessionId] = useState<string>("");
  const [createdTask, setCreatedTask] = useState<DharmaTask | null>(null);
  const [revealed, setRevealed] = useState(false);
  const [meaningAnswer, setMeaningAnswer] = useState("");
  const [devices, setDevices] = useState<MediaDeviceInfo[]>([]);
  const [selectedDeviceId, setSelectedDeviceId] = useState<string>("");

  const active = useRef<AbortController | null>(null);
  const melodyStop = useRef<(() => void) | null>(null);
  const autoOpenedRef = useRef(false);
  const [audio] = useState(() => new Audio());
  const filterSet = filterItemIds?.length ? new Set(filterItemIds) : null;
  const clips = filterSet ? allClips.filter((c) => filterSet.has(c.item_id)) : allClips;
  const clip = clips[index] ?? clips[0];

  useEffect(() => {
    const player = audio;
    return () => {
      active.current?.abort();
      melodyStop.current?.();
      if (player.hasAttribute("src")) player.pause();
      player.removeAttribute("src");
    };
  }, [audio]);

  useEffect(() => {
    if (!navigator.mediaDevices?.enumerateDevices) return;
    navigator.mediaDevices
      .enumerateDevices()
      .then((list) => {
        const inputs = list.filter((d) => d.kind === "audioinput");
        setDevices(inputs);
      })
      .catch(() => undefined);
  }, []);

  const load = useCallback(async () => {
    setBusy(true);
    try {
      const data = await callAuthed<{ items: Clip[] }>(
        conn,
        "GET",
        `/api/bhasa/packs/${encodeURIComponent(pack)}`,
      );
      const available = data.items.filter(
        (c) => c.kind === "audio" && c.asset_url && c.payload.pitch_contour?.length,
      );
      setAllClips(available);
      setIndex(0);
      setComparison(null);
      setRevealed(false);
      setMessage(available.length ? "" : "No pitch clips in this language yet.");
    } catch {
      setMessage("Cannot load audio. Check your host connection.");
    } finally {
      setBusy(false);
    }
  }, [conn, pack]);

  useEffect(() => {
    if (autoOpen && !autoOpenedRef.current && allClips.length === 0) {
      autoOpenedRef.current = true;
      void load();
    }
  }, [allClips.length, autoOpen, load]);

  useEffect(() => {
    if (!clip) return;
    const controller = new AbortController();
    const player = audio;
    let objectUrl = "";
    setBusy(true);
    async function prepare(item: Clip) {
      const blob = await loadPackAudio(conn, item.asset_url, controller.signal);
      if (controller.signal.aborted) return;
      objectUrl = URL.createObjectURL(blob);
      player.src = objectUrl;
    }
    prepare(clip)
      .catch(() => {
        if (!controller.signal.aborted) setMessage("Reference unavailable. Try another clip.");
      })
      .finally(() => {
        if (!controller.signal.aborted) setBusy(false);
      });
    return () => {
      controller.abort();
      if (player.hasAttribute("src")) player.pause();
      player.removeAttribute("src");
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [clip, conn, audio]);

  async function recordListeningSession(targetClip: Clip, responseText: string) {
    if (!conn.permissions.includes("confirm")) return;
    try {
      const sid = sessionId();
      await callAuthed(conn, "POST", "/api/bhasa/sessions", {
        session_id: sid,
        pack_id: pack,
        dharma_task_id: dharmaTaskId ?? createdTask?.id,
        modality: "listening",
        attempts: [{ item_id: targetClip.item_id, response: responseText }],
      });
      setSavedClipIds((prev) => ({ ...prev, [targetClip.item_id]: true }));
      setLastSessionId(sid);
      onSessionSaved?.(sid);
      onSaved?.();
    } catch {
      // Non-fatal: feedback is still shown if offline or unconfirmed.
    }
  }

  function playSpoken(rate: number) {
    melodyStop.current?.();
    audio.playbackRate = rate;
    audio.currentTime = 0;
    void audio.play().catch(() => setMessage("Cannot play this clip."));
  }

  async function shadow() {
    if (!clip) return;
    audio.pause();
    melodyStop.current?.();
    const controller = new AbortController();
    active.current = controller;
    setRecording(true);
    setComparison(null);
    setMicLevel(0);
    setProgress(0);
    setMessage("Speak the phrase aloud now…");
    try {
      const result = await listenDetailed(
        clip.payload.pitch_contour,
        clip.payload.duration_ms,
        controller.signal,
        {
          deviceId: selectedDeviceId || undefined,
          onLevel: setMicLevel,
          onProgress: setProgress,
        },
      );
      if (!controller.signal.aborted) {
        setComparison(result);
        setMessage(result.feedback);
        if (result.matched && clip.payload.accepted?.[0]) {
          await recordListeningSession(clip, clip.payload.accepted[0]);
        }
      }
    } catch (e) {
      if (!controller.signal.aborted)
        setMessage(
          e instanceof DOMException && e.name === "NotAllowedError"
            ? "Microphone access denied. Allow it or confirm the meaning below."
            : "Microphone unavailable. Check your input or confirm the meaning below.",
        );
    } finally {
      if (active.current === controller) {
        setRecording(false);
        setMicLevel(0);
        setProgress(0);
      }
    }
  }

  async function submitMeaningCheck() {
    if (!clip || !meaningAnswer.trim()) return;
    setBusy(true);
    try {
      const sid = sessionId();
      const res = await callAuthed<{
        correct_count: number;
        results: { correct: boolean; expected: string }[];
      }>(conn, "POST", "/api/bhasa/sessions", {
        session_id: sid,
        pack_id: pack,
        dharma_task_id: dharmaTaskId ?? createdTask?.id,
        modality: "listening",
        attempts: [{ item_id: clip.item_id, response: meaningAnswer.trim() }],
      });
      const ok = res.correct_count > 0;
      setMessage(
        ok
          ? "Listening check saved!"
          : `Expected "${res.results[0]?.expected ?? clip.payload.translation}". Listen again and retry.`,
      );
      if (ok) {
        setSavedClipIds((prev) => ({ ...prev, [clip.item_id]: true }));
        setLastSessionId(sid);
        onSessionSaved?.(sid);
        setRevealed(true);
        setMeaningAnswer("");
        onSaved?.();
      }
    } catch {
      setMessage("Could not save listening check.");
    } finally {
      setBusy(false);
    }
  }

  const targetPoints = clip ? contourPoints(clip.payload.pitch_contour, 260, 72) : "";
  const observedPoints = comparison?.observedNormalized.length
    ? contourPoints(comparison.observedNormalized, 260, 72)
    : "";
  const showTranscript = clip ? revealed || Boolean(savedClipIds[clip.item_id]) : false;

  return (
    <section className="bhasa-card space-y-4 p-6" aria-label="Listening">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="bhasa-cap">Listening & Shadowing{unitTitle ? ` · ${unitTitle}` : ""}</h2>
        {clip && savedClipIds[clip.item_id] && (
          <span className="inline-flex items-center gap-1 font-mono text-xs" style={{ color: "var(--lime)" }}>
            <CheckCircle2 className="h-3.5 w-3.5" aria-hidden="true" />
            Saved
          </span>
        )}
      </div>

      {!clip ? (
        <button type="button" disabled={busy} className="bhasa-btn-ghost" onClick={() => void load()}>
          {busy ? "Loading…" : "Explore listening clips"}
        </button>
      ) : (
        <>
          <select
            className="bhasa-input"
            aria-label="Phrase"
            value={index}
            disabled={recording}
            onChange={(e) => {
              setIndex(Number(e.target.value));
              setComparison(null);
              setRevealed(false);
              setMeaningAnswer("");
              setMessage("");
            }}
          >
            {clips.map((c, i) => (
              <option key={c.item_id} value={i}>
                {revealed || savedClipIds[c.item_id] ? c.payload.text : `Phrase ${i + 1} of ${clips.length}`}
              </option>
            ))}
          </select>

          {showTranscript ? (
            <>
              <div className="space-y-1">
                <p className="text-lg font-medium" lang={pack}>
                  {clip.payload.text}
                </p>
                <p className="text-sm" style={{ color: "var(--ink-muted)" }}>
                  {clip.payload.reading} · {clip.payload.translation}
                </p>
              </div>

              {/* Visual Pitch Contour Chart */}
              <div
                className="rounded-xl border p-3"
                style={{ background: "var(--surface-2)", borderColor: "var(--border-subtle)" }}
              >
                <div
                  className="mb-1 flex items-center justify-between font-mono text-[11px]"
                  style={{ color: "var(--ink-muted)" }}
                >
                  <span>Pitch contour (Low → High)</span>
                  {comparison?.observedNormalized.length ? (
                    <span style={{ color: comparison.matched ? "var(--lime)" : "var(--accent-amber)" }}>
                      Your pitch · {comparison.score}% match
                    </span>
                  ) : (
                    <span>Reference guide</span>
                  )}
                </div>
                <svg
                  viewBox="0 0 260 72"
                  className="h-18 w-full"
                  role="img"
                  aria-label="Pitch contour comparison chart"
                >
                  <line
                    x1="12"
                    y1="36"
                    x2="248"
                    y2="36"
                    stroke="currentColor"
                    strokeOpacity="0.12"
                    strokeDasharray="3 3"
                  />
                  <polyline
                    fill="none"
                    stroke="#9fe870"
                    strokeWidth="2.5"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    points={targetPoints}
                  />
                  {observedPoints && (
                    <polyline
                      fill="none"
                      stroke="#f6c453"
                      strokeWidth="2"
                      strokeDasharray="4 2"
                      strokeLinecap="round"
                      strokeLinejoin="round"
                      points={observedPoints}
                    />
                  )}
                </svg>
              </div>
            </>
          ) : (
            <div
              className="flex flex-wrap items-center justify-between gap-2 rounded-xl border p-3"
              style={{ background: "var(--surface-2)", borderColor: "var(--border-subtle)" }}
            >
              <div className="space-y-0.5">
                <p className="text-sm font-medium">Listen first</p>
                <p className="text-xs" style={{ color: "var(--ink-muted)" }}>
                  Play the spoken phrase and enter what you heard before revealing the script.
                </p>
              </div>
              <button type="button" className="bhasa-btn-ghost text-xs" onClick={() => setRevealed(true)}>
                Reveal transcript &amp; shadow
              </button>
            </div>
          )}

          {/* Spoken Playback + Pitch Melody Guide */}
          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              className="bhasa-btn-primary"
              disabled={busy || recording}
              onClick={() => playSpoken(1.0)}
            >
              <Volume2 className="h-4 w-4" aria-hidden="true" />
              Play spoken phrase
            </button>
            <button
              type="button"
              className="bhasa-btn-ghost"
              disabled={busy || recording}
              onClick={() => playSpoken(0.75)}
            >
              <Play className="h-3.5 w-3.5" aria-hidden="true" />
              Slow (0.75×)
            </button>
            <button
              type="button"
              className="bhasa-btn-ghost"
              disabled={busy || recording}
              onClick={() => {
                audio.pause();
                melodyStop.current?.();
                melodyStop.current = playPitchMelody(clip.payload.pitch_contour, clip.payload.duration_ms);
              }}
            >
              Play pitch melody
            </button>
          </div>

          {/* Microphone Selection + Shadowing Controls */}
          <div className="space-y-2 border-t pt-3" style={{ borderColor: "var(--border-subtle)" }}>
            {devices.length > 1 && (
              <label className="block text-xs" style={{ color: "var(--ink-muted)" }}>
                Microphone
                <select
                  className="bhasa-input mt-1 text-xs"
                  value={selectedDeviceId}
                  disabled={recording}
                  onChange={(e) => setSelectedDeviceId(e.target.value)}
                >
                  <option value="">Default system microphone</option>
                  {devices.map((d, di) => (
                    <option key={d.deviceId || di} value={d.deviceId}>
                      {d.label || `Microphone ${di + 1}`}
                    </option>
                  ))}
                </select>
              </label>
            )}

            <div className="flex flex-wrap items-center gap-2">
              {recording ? (
                <button
                  type="button"
                  className="bhasa-btn-ghost"
                  onClick={() => {
                    active.current?.abort();
                    setRecording(false);
                    setMessage("Stopped.");
                  }}
                >
                  Stop recording
                </button>
              ) : (
                <button type="button" className="bhasa-btn-ghost" onClick={() => void shadow()}>
                  <Mic className="h-4 w-4" aria-hidden="true" />
                  Shadow with microphone
                </button>
              )}
              <span className="text-xs" style={{ color: "var(--ink-muted)" }}>
                Audio stays on device and is discarded after comparison.
              </span>
            </div>

            {recording && (
              <div className="space-y-1.5">
                <div
                  className="flex justify-between font-mono text-[11px]"
                  style={{ color: "var(--ink-muted)" }}
                >
                  <span>Input level</span>
                  <span>{Math.round(progress * 100)}%</span>
                </div>
                <div
                  className="h-1.5 w-full overflow-hidden rounded-full"
                  style={{ background: "var(--surface-2)" }}
                >
                  <div
                    className="h-full rounded-full transition-all"
                    style={{ width: `${Math.round(micLevel * 100)}%`, background: "var(--lime)" }}
                  />
                </div>
              </div>
            )}
          </div>

          {/* Meaning Confirmation Fallback (saves listening FSRS even without a mic) */}
          {conn.permissions.includes("confirm") && (
            <form
              className="flex flex-col gap-2 border-t pt-3 sm:flex-row"
              style={{ borderColor: "var(--border-subtle)" }}
              onSubmit={(e) => {
                e.preventDefault();
                void submitMeaningCheck();
              }}
            >
              <input
                type="text"
                aria-label="What did you hear?"
                className="bhasa-input text-sm"
                placeholder="Type the English meaning or reading to mark heard…"
                value={meaningAnswer}
                onChange={(e) => setMeaningAnswer(e.target.value)}
              />
              <button
                type="submit"
                disabled={busy || !meaningAnswer.trim()}
                className="bhasa-btn-ghost shrink-0 text-xs"
              >
                Confirm heard
              </button>
            </form>
          )}
        </>
      )}

      {message && (
        <p role="status" className="text-sm">
          {message}
        </p>
      )}
      {clip && savedClipIds[clip.item_id] && (
        <DharmaSyncPanel
          conn={conn}
          pack={pack}
          sessionId={lastSessionId}
          summary={`Listening · ${clip.payload.text}${unitTitle ? ` (${unitTitle})` : ""}`}
          linkedTaskId={dharmaTaskId ?? createdTask?.id}
          linkedTaskTitle={dharmaTaskTitle ?? createdTask?.title}
          soulTreeNode={soulTreeNode}
          defaultTaskTitle={unitTitle ? `Practice ${unitTitle}` : undefined}
          alreadyCheckedIn={alreadyCheckedIn}
          onCheckedIn={(taskId) => {
            onDharmaCheckedIn?.(taskId);
            onSaved?.();
          }}
          onTaskLinked={(task) => {
            setCreatedTask(task);
            onTaskLinked?.(task);
            onSaved?.();
          }}
        />
      )}
    </section>
  );
}
