import { AudioLines, Clock, Disc3, ExternalLink, Laptop, Music2, RefreshCw } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import type { Connection } from "../api/client";
import { FALLBACK_RAGA_SUMMARY, hostApi, type RagaSummary } from "../api/host";
import { type DomainAppStatus, platform } from "../platform";

const RAGA_BUNDLE_ID = "org.omnios.raga";

interface Props {
  conn: Connection;
  onFlash: (message: string | null) => void;
}

function formatSyncTime(iso: string | null | undefined): string {
  if (!iso) return "Not synced yet";
  const ts = Date.parse(iso);
  if (Number.isNaN(ts)) return iso;
  return new Date(ts).toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function RagaDomain({ conn, onFlash }: Props) {
  const isDesktop = platform.capabilities.nativeLauncher;

  const [summary, setSummary] = useState<RagaSummary | null>(null);
  const [appStatus, setAppStatus] = useState<DomainAppStatus | null>(null);
  const [launching, setLaunching] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setRefreshing(true);
    setError(null);
    try {
      const [sum, native] = await Promise.all([
        hostApi.getRagaSummary(conn),
        isDesktop ? platform.checkDomainApp(RAGA_BUNDLE_ID).catch(() => null) : Promise.resolve(null),
      ]);
      setSummary(sum ?? FALLBACK_RAGA_SUMMARY);
      setAppStatus(native);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load Raga summary.");
      setSummary(FALLBACK_RAGA_SUMMARY);
    } finally {
      setRefreshing(false);
    }
  }, [conn, isDesktop]);

  useEffect(() => {
    void load();
  }, [load]);

  async function handleLaunchRaga() {
    setLaunching(true);
    try {
      const res = await platform.launchDomainApp(summary?.desktop_bundle_id || RAGA_BUNDLE_ID, conn.bridge);
      if (res.launched) {
        onFlash(res.detail || "Opened Raga Studio.");
      } else {
        onFlash(res.detail || "Could not launch Raga Studio.");
      }
    } catch (err) {
      onFlash(err instanceof Error ? err.message : "Could not launch Raga Studio.");
    } finally {
      setLaunching(false);
    }
  }

  const maxArtistPlays = Math.max(1, ...(summary?.top_artists.map((a) => a.plays) ?? [1]));

  return (
    <section
      aria-labelledby="raga-domain-title"
      className="mx-auto max-w-5xl space-y-6 px-5 py-6 pb-24 md:pb-12"
    >
      {/* Header */}
      <div
        className="flex flex-wrap items-end justify-between gap-4 border-b pb-5"
        style={{ borderColor: "var(--border-subtle)" }}
      >
        <div className="flex items-center gap-3.5">
          <div
            className="flex h-11 w-11 items-center justify-center rounded-lg border"
            style={{
              background: "var(--surface-active)",
              borderColor: "color-mix(in srgb, var(--lime) 40%, transparent)",
              color: "var(--lime)",
            }}
            aria-hidden="true"
          >
            <svg width="24" height="22" viewBox="0 0 36 32" fill="none" aria-hidden="true">
              <title>Raga waveform emblem</title>
              <path
                d="M2 19Q8 -3 13 17T23 16T34 14"
                stroke="currentColor"
                strokeWidth="3.6"
                strokeLinecap="round"
              />
            </svg>
          </div>
          <div>
            <p className="studio-cap mb-1">Domain · Audio &amp; Listening</p>
            <h1 id="raga-domain-title" className="font-display text-3xl font-semibold tracking-tight">
              Raga
            </h1>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {isDesktop && appStatus?.installed && (
            <button
              type="button"
              className="sanctuary-btn-primary text-xs"
              onClick={() => void handleLaunchRaga()}
              disabled={launching}
            >
              <ExternalLink className="h-3.5 w-3.5" aria-hidden="true" />
              {launching ? "Opening…" : "Open Raga Studio"}
            </button>
          )}
          <button
            type="button"
            className="sanctuary-btn-ghost text-xs"
            onClick={() => void load()}
            disabled={refreshing}
          >
            <RefreshCw className={`h-3.5 w-3.5 ${refreshing ? "animate-spin" : ""}`} aria-hidden="true" />
            Refresh
          </button>
        </div>
      </div>

      {/* Desktop vs Web runtime notice */}
      {isDesktop ? (
        appStatus && !appStatus.installed ? (
          <div
            className="sanctuary-card flex flex-wrap items-center justify-between gap-4 p-4"
            style={{ borderColor: "color-mix(in srgb, var(--lime) 30%, var(--border-subtle))" }}
          >
            <div className="flex items-start gap-3">
              <Laptop
                className="mt-0.5 h-4 w-4 shrink-0"
                style={{ color: "var(--lime)" }}
                aria-hidden="true"
              />
              <div className="space-y-1">
                <div className="text-sm font-semibold">Raga Studio desktop app not detected</div>
                <p className="text-xs" style={{ color: "var(--ink-secondary)" }}>
                  {appStatus.platform === "macos" ? (
                    <>
                      Install <span className="font-mono">Raga</span> (
                      <span className="font-mono">{RAGA_BUNDLE_ID}</span>) into Applications to unlock local
                      lossless playback, WebGL visualizers, and real-time DSP controls from Omni Desktop.
                    </>
                  ) : appStatus.platform === "windows" ? (
                    "Install Raga Desktop for Windows to unlock local lossless playback, WebGL visualizers, and real-time DSP controls from Omni Desktop."
                  ) : (
                    "Install Raga Desktop on this device to unlock local lossless playback, WebGL visualizers, and real-time DSP controls from Omni Desktop."
                  )}
                </p>
              </div>
            </div>
            <button type="button" className="sanctuary-btn-ghost text-xs" onClick={() => void load()}>
              Re-check install
            </button>
          </div>
        ) : appStatus?.installed ? (
          <div className="sanctuary-card flex flex-wrap items-center justify-between gap-3 px-4 py-3 text-xs">
            <span className="inline-flex items-center gap-2" style={{ color: "var(--ink-secondary)" }}>
              <AudioLines className="h-4 w-4" style={{ color: "var(--lime)" }} aria-hidden="true" />
              <span>
                Raga Studio installed on this {appStatus.platform} device
                {appStatus.path ? (
                  <>
                    {" "}
                    (<span className="font-mono">{appStatus.path}</span>)
                  </>
                ) : null}
                .
              </span>
            </span>
          </div>
        ) : null
      ) : (
        <div
          className="sanctuary-card flex items-start gap-3 p-4 text-xs"
          style={{ color: "var(--ink-secondary)" }}
        >
          <Disc3 className="mt-0.5 h-4 w-4 shrink-0" style={{ color: "var(--lime)" }} aria-hidden="true" />
          <p className="m-0 leading-relaxed">
            This web view shows host-synced listening telemetry from your Omni Host. Full local lossless audio
            playback, waveform transport, and DSP Studio run natively in{" "}
            <strong style={{ color: "var(--ink-primary)" }}>Raga Desktop</strong>.
          </p>
        </div>
      )}

      {error && (
        <p
          role="alert"
          className="rounded-lg border px-4 py-3 text-sm"
          style={{
            background: "var(--accent-rose-soft)",
            borderColor: "color-mix(in srgb, var(--accent-rose) 40%, transparent)",
            color: "var(--accent-rose)",
          }}
        >
          {error}
        </p>
      )}

      {!summary ? (
        <div className="grid gap-3 sm:grid-cols-3">
          {["a", "b", "c"].map((k) => (
            <div key={k} className="sanctuary-card h-24 animate-pulse" />
          ))}
        </div>
      ) : (
        <>
          {/* Summary Stats */}
          <div className="grid gap-3 sm:grid-cols-3">
            <div className="sanctuary-card p-4">
              <div className="studio-cap">Tracks Indexed</div>
              <div
                className="mt-2 font-mono text-2xl font-semibold tabular-nums"
                style={{ color: "var(--lime)" }}
              >
                {summary.tracks_count.toLocaleString()}
              </div>
              <div className="mt-1 font-mono text-[11px]" style={{ color: "var(--ink-muted)" }}>
                {summary.available ? "Host Raga DB connected" : "Raga DB not configured on host"}
              </div>
            </div>

            <div className="sanctuary-card p-4">
              <div className="studio-cap">Top Artists</div>
              <div className="mt-2 font-mono text-2xl font-semibold tabular-nums">
                {summary.top_artists.length}
              </div>
              <div className="mt-1 truncate text-xs" style={{ color: "var(--ink-muted)" }}>
                {summary.top_artists[0]
                  ? `Top: ${summary.top_artists[0].name} (${summary.top_artists[0].plays} plays)`
                  : "No listening data yet"}
              </div>
            </div>

            <div className="sanctuary-card p-4">
              <div className="studio-cap">Last Synced</div>
              <div className="mt-2 font-mono text-sm font-medium">
                {formatSyncTime(summary.last_synced_at)}
              </div>
              <div className="mt-1 font-mono text-[11px]" style={{ color: "var(--ink-muted)" }}>
                {summary.configured ? "Spotify / Library sync active" : "Waiting for first sync"}
              </div>
            </div>
          </div>

          {/* Two-column listening breakdown */}
          <div className="grid gap-4 lg:grid-cols-2">
            {/* Recent Plays */}
            <div className="sanctuary-card flex flex-col p-5">
              <div className="mb-4 flex items-center justify-between">
                <h2 className="studio-cap">Recent Plays</h2>
                <Clock className="h-3.5 w-3.5" style={{ color: "var(--ink-muted)" }} aria-hidden="true" />
              </div>

              {summary.recent_plays.length === 0 ? (
                <p className="text-sm" style={{ color: "var(--ink-muted)" }}>
                  No recent plays recorded on this host yet.
                </p>
              ) : (
                <ul className="space-y-2.5">
                  {summary.recent_plays.map((play) => (
                    <li
                      key={`${play.played_at}-${play.artist_name}-${play.track_name}`}
                      className="flex items-center justify-between gap-3 border-b pb-2.5 last:border-b-0 last:pb-0"
                      style={{ borderColor: "var(--border-subtle)" }}
                    >
                      <div className="min-w-0">
                        <div className="truncate text-sm font-medium">{play.track_name}</div>
                        <div className="truncate text-xs" style={{ color: "var(--ink-muted)" }}>
                          {play.artist_name}
                        </div>
                      </div>
                      <time
                        className="shrink-0 font-mono text-[11px] tabular-nums"
                        style={{ color: "var(--ink-muted)" }}
                      >
                        {formatSyncTime(play.played_at)}
                      </time>
                    </li>
                  ))}
                </ul>
              )}
            </div>

            {/* Top Artists */}
            <div className="sanctuary-card flex flex-col p-5">
              <div className="mb-4 flex items-center justify-between">
                <h2 className="studio-cap">Top Artists</h2>
                <Music2 className="h-3.5 w-3.5" style={{ color: "var(--ink-muted)" }} aria-hidden="true" />
              </div>

              {summary.top_artists.length === 0 ? (
                <p className="text-sm" style={{ color: "var(--ink-muted)" }}>
                  Top artists will appear once Raga listening telemetry syncs to your host.
                </p>
              ) : (
                <ul className="space-y-3">
                  {summary.top_artists.map((artist) => {
                    const pct = Math.max(8, Math.round((artist.plays / maxArtistPlays) * 100));
                    return (
                      <li key={artist.name} className="space-y-1">
                        <div className="flex items-baseline justify-between gap-3 text-sm">
                          <span className="truncate font-medium">{artist.name}</span>
                          <span
                            className="shrink-0 font-mono text-xs tabular-nums"
                            style={{ color: "var(--lime)" }}
                          >
                            {artist.plays} plays
                          </span>
                        </div>
                        <div
                          className="h-1.5 w-full overflow-hidden rounded-full"
                          style={{ background: "var(--surface-2)" }}
                        >
                          <div
                            className="h-full rounded-full"
                            style={{ width: `${pct}%`, backgroundColor: "var(--lime)" }}
                          />
                        </div>
                      </li>
                    );
                  })}
                </ul>
              )}
            </div>
          </div>
        </>
      )}
    </section>
  );
}
