import { useCallback, useEffect, useRef, useState } from "react";
import { callAuthed } from "../lib/api";
import { listen } from "../lib/pitch";
import type { HostConnection } from "../lib/storage";
import { hostFetch } from "../lib/transport";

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
  };
}
export function Shadowing({
  conn,
  pack,
  filterItemIds,
  autoOpen = false,
}: {
  conn: HostConnection;
  pack: string;
  filterItemIds?: string[];
  autoOpen?: boolean;
}) {
  const [allClips, setAllClips] = useState<Clip[]>([]);
  const [index, setIndex] = useState(0);
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const [recording, setRecording] = useState(false);
  const active = useRef<AbortController | null>(null);
  const autoOpenedRef = useRef(false);
  const [audio] = useState(() => new Audio());
  const filterSet = filterItemIds?.length ? new Set(filterItemIds) : null;
  const clips = filterSet ? allClips.filter((c) => filterSet.has(c.item_id)) : allClips;
  const clip = clips[index] ?? clips[0];
  useEffect(() => {
    const player = audio;
    return () => {
      active.current?.abort();
      if (player.hasAttribute("src")) player.pause();
      player.removeAttribute("src");
    };
  }, [audio]);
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
      const url = new URL(item.asset_url, conn.bridge);
      if (url.origin !== new URL(conn.bridge).origin || !url.pathname.startsWith("/api/bhasa/packs/"))
        throw new Error();
      const passkey = conn.auth === "passkey";
      const response = await hostFetch(url.href, {
        headers: passkey
          ? { "X-Atma-Connection": conn.connectionId }
          : { Authorization: `Bearer ${conn.credential}` },
        credentials: passkey ? "same-origin" : "omit",
        redirect: "error",
        cache: "no-store",
        signal: controller.signal,
        timeoutMs: 12000,
      });
      if (!response.ok) throw new Error();
      const blob = await response.blob();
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
  async function shadow() {
    if (!clip) return;
    audio.pause();
    const controller = new AbortController();
    active.current = controller;
    setRecording(true);
    setMessage("Allow microphone access, then repeat the phrase.");
    try {
      const feedback = await listen(clip.payload.pitch_contour, clip.payload.duration_ms, controller.signal);
      if (!controller.signal.aborted) setMessage(feedback);
    } catch (e) {
      if (!controller.signal.aborted)
        setMessage(
          e instanceof DOMException && e.name === "NotAllowedError"
            ? "Microphone access denied. Allow it or continue listening."
            : "Microphone unavailable. Check your input and secure connection.",
        );
    } finally {
      if (active.current === controller) setRecording(false);
    }
  }
  return (
    <section className="bhasa-card p-6 space-y-4" aria-label="Listening">
      <h2 className="bhasa-cap">Listening and shadowing</h2>
      {!clip ? (
        <button type="button" disabled={busy} className="bhasa-btn-ghost" onClick={() => void load()}>
          Explore pitch clips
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
              setMessage("");
            }}
          >
            {clips.map((c, i) => (
              <option key={c.item_id} value={i}>
                {c.payload.text}
              </option>
            ))}
          </select>
          <p>
            {clip.payload.reading} · {clip.payload.translation}
          </p>
          <p className="text-sm">
            The tones model pitch. Say the phrase aloud to follow the pattern. Your microphone runs for a few
            seconds. Voice samples stay on this device and are discarded.
          </p>
          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              className="bhasa-btn-ghost"
              disabled={busy || recording}
              onClick={() => {
                audio.currentTime = 0;
                void audio.play().catch(() => setMessage("Cannot play this clip."));
              }}
            >
              Play pitch pattern
            </button>
            {recording ? (
              <button
                type="button"
                className="bhasa-btn-ghost"
                onClick={() => {
                  active.current?.abort();
                  setRecording(false);
                  setMessage("Skipped.");
                }}
              >
                Stop and skip
              </button>
            ) : (
              <button type="button" className="bhasa-btn-primary" onClick={() => void shadow()}>
                Try with microphone
              </button>
            )}
          </div>
        </>
      )}
      <p role="status">{message}</p>
    </section>
  );
}
