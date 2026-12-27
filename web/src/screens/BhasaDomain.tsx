import { BookOpen, ExternalLink, GraduationCap, Languages, RefreshCw } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import type { Connection, Task } from "../api/client";
import { type BhasaSummary, FALLBACK_BHASA_SUMMARY, hostApi } from "../api/host";
import type { StudioRoute } from "../components/CommandPalette";
import { type DomainAppStatus, platform } from "../platform";

const BHASA_BUNDLE_ID = "org.omnios.bhasa";

interface Props {
  conn: Connection;
  tasks: Task[];
  onNavigate: (route: StudioRoute) => void;
  onFlash: (message: string | null) => void;
}

function formatTime(iso: string | null | undefined): string {
  if (!iso) return "No sessions yet";
  const ts = Date.parse(iso);
  if (Number.isNaN(ts)) return iso;
  return new Date(ts).toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function isLanguageTask(task: Task): boolean {
  if (!task.is_active) return false;
  const paths = task.soul_tree_paths ?? [];
  return paths.some((p) => {
    const joined = p.path.join("/").toLowerCase();
    const normalized = `${p.category ?? ""}/${joined}`.toLowerCase();
    return normalized.includes("mental/languages") || joined.startsWith("languages");
  });
}

export function BhasaDomain({ conn, tasks, onNavigate, onFlash }: Props) {
  const isDesktop = platform.capabilities.nativeLauncher;

  const [summary, setSummary] = useState<BhasaSummary | null>(null);
  const [appStatus, setAppStatus] = useState<DomainAppStatus | null>(null);
  const [launching, setLaunching] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const languageTasks = useMemo(() => tasks.filter(isLanguageTask), [tasks]);

  const load = useCallback(async () => {
    setRefreshing(true);
    setError(null);
    try {
      const [sum, native] = await Promise.all([
        hostApi.getBhasaSummary(conn),
        isDesktop ? platform.checkDomainApp(BHASA_BUNDLE_ID).catch(() => null) : Promise.resolve(null),
      ]);
      setSummary(sum ?? FALLBACK_BHASA_SUMMARY);
      setAppStatus(native);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load Bhasa summary.");
      setSummary(FALLBACK_BHASA_SUMMARY);
    } finally {
      setRefreshing(false);
    }
  }, [conn, isDesktop]);

  useEffect(() => {
    void load();
  }, [load]);

  async function handleLaunchDesktop() {
    setLaunching(true);
    try {
      const res = await platform.launchDomainApp(summary?.desktop_bundle_id || BHASA_BUNDLE_ID, conn.bridge);
      onFlash(res.detail || (res.launched ? "Opened Bhasa." : "Could not launch Bhasa."));
    } catch (err) {
      onFlash(err instanceof Error ? err.message : "Could not launch Bhasa.");
    } finally {
      setLaunching(false);
    }
  }

  const mountedHref = summary?.app_mounted
    ? `${conn.bridge.replace(/\/$/, "")}${summary.app_url || "/domains/bhasa/"}`
    : null;

  return (
    <section
      aria-labelledby="bhasa-domain-title"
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
            <Languages className="h-5 w-5" />
          </div>
          <div>
            <p className="studio-cap mb-1">Domain · Language &amp; Linguistics</p>
            <h1 id="bhasa-domain-title" className="font-display text-3xl font-semibold tracking-tight">
              Bhasa
            </h1>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {isDesktop && appStatus?.installed && (
            <button
              type="button"
              className="sanctuary-btn-primary text-xs"
              onClick={() => void handleLaunchDesktop()}
              disabled={launching}
            >
              <ExternalLink className="h-3.5 w-3.5" aria-hidden="true" />
              {launching ? "Opening..." : "Open Bhasa"}
            </button>
          )}
          {mountedHref && (
            <a
              href={mountedHref}
              className="sanctuary-btn-primary text-xs"
              target="_blank"
              rel="noopener noreferrer"
            >
              <ExternalLink className="h-3.5 w-3.5" aria-hidden="true" />
              Launch Bhasa App
            </a>
          )}
          <button type="button" className="sanctuary-btn-ghost text-xs" onClick={() => onNavigate("exams")}>
            <GraduationCap className="h-3.5 w-3.5" aria-hidden="true" />
            Open Atma Exams
          </button>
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
              <div className="studio-cap">Packs &amp; Items</div>
              <div
                className="mt-2 font-mono text-2xl font-semibold tabular-nums"
                style={{ color: "var(--lime)" }}
              >
                {summary.packs_count} / {summary.items_count}
              </div>
              <div className="mt-1 font-mono text-[11px]" style={{ color: "var(--ink-muted)" }}>
                {summary.available ? "Host Bhasa DB connected" : "Bhasa DB not configured on host"}
              </div>
            </div>

            <div className="sanctuary-card p-4">
              <div className="studio-cap">Due &amp; Stabilized</div>
              <div className="mt-2 font-mono text-2xl font-semibold tabular-nums">
                {summary.due_count} / {summary.known_count}
              </div>
              <div className="mt-1 font-mono text-[11px]" style={{ color: "var(--ink-muted)" }}>
                Zero-AI FSRS-5 queue
              </div>
            </div>

            <div className="sanctuary-card p-4">
              <div className="studio-cap">Focus Pins &amp; Sessions</div>
              <div className="mt-2 font-mono text-2xl font-semibold tabular-nums">
                {summary.active_pins_count} / {summary.sessions_count}
              </div>
              <div className="mt-1 font-mono text-[11px]" style={{ color: "var(--ink-muted)" }}>
                {formatTime(summary.last_session_at)}
              </div>
            </div>
          </div>

          {!summary.app_mounted && (
            <div className="sanctuary-card px-5 py-4 text-sm" style={{ color: "var(--ink-muted)" }}>
              The standalone Bhasa Studio PWA (<code>bhasa/app/dist/</code>) is not built on this host yet.
              Once built, Omni mounts it at <code>{summary.app_url || "/domains/bhasa/"}</code> behind your
              existing sign-in.
            </div>
          )}

          {/* Two-column breakdown */}
          <div className="grid gap-4 lg:grid-cols-2">
            <div className="sanctuary-card flex flex-col p-5">
              <div className="mb-4 flex items-center justify-between">
                <h2 className="studio-cap">Packs &amp; Exam Readiness</h2>
                <GraduationCap
                  className="h-3.5 w-3.5"
                  style={{ color: "var(--ink-muted)" }}
                  aria-hidden="true"
                />
              </div>

              {summary.packs.length === 0 ? (
                <p className="text-sm" style={{ color: "var(--ink-muted)" }}>
                  No language packs synced yet. Run <code>bhasa packs sync</code> on the host.
                </p>
              ) : (
                <ul className="space-y-3">
                  {summary.packs.map((pack) => {
                    const hints = summary.exam_readiness_hint.filter((h) => h.pack_id === pack.pack_id);
                    return (
                      <li
                        key={pack.pack_id}
                        className="border-b pb-3 last:border-b-0 last:pb-0"
                        style={{ borderColor: "var(--border-subtle)" }}
                      >
                        <div className="flex items-baseline justify-between gap-3 text-sm">
                          <span className="font-medium">
                            {pack.title}{" "}
                            <span className="font-mono text-xs" style={{ color: "var(--ink-muted)" }}>
                              ({pack.pack_id} v{pack.version})
                            </span>
                          </span>
                          <span className="font-mono text-xs tabular-nums" style={{ color: "var(--lime)" }}>
                            {pack.item_count} items
                          </span>
                        </div>
                        {hints.length > 0 && (
                          <div className="mt-2 space-y-1.5">
                            {hints.map((h) => (
                              <div key={`${h.pack_id}:${h.level}`} className="space-y-1">
                                <div className="flex justify-between font-mono text-[11px]">
                                  <span style={{ color: "var(--ink-muted)" }}>
                                    {h.level.toUpperCase()}: {h.stable_items}/{h.total_items}
                                  </span>
                                  <span
                                    style={{
                                      color: h.ready_for_atma_exam ? "var(--lime)" : "var(--ink-muted)",
                                    }}
                                  >
                                    {h.readiness_pct}%{h.ready_for_atma_exam ? " · Exam ready" : ""}
                                  </span>
                                </div>
                                <div
                                  className="h-1.5 w-full overflow-hidden rounded-full"
                                  style={{ background: "var(--surface-2)" }}
                                >
                                  <div
                                    className="h-full rounded-full"
                                    style={{
                                      width: `${Math.max(2, Math.min(100, Math.round(h.readiness_pct)))}%`,
                                      backgroundColor: "var(--lime)",
                                    }}
                                  />
                                </div>
                              </div>
                            ))}
                          </div>
                        )}
                      </li>
                    );
                  })}
                </ul>
              )}
              <p className="mt-4 text-xs" style={{ color: "var(--ink-muted)" }}>
                Practice stays in Bhasa. Atma Level Exams remain the sole verified stage gate.
              </p>
            </div>

            <div className="sanctuary-card flex flex-col p-5">
              <div className="mb-4 flex items-center justify-between">
                <h2 className="studio-cap">Dharma Language Tasks</h2>
                <BookOpen className="h-3.5 w-3.5" style={{ color: "var(--ink-muted)" }} aria-hidden="true" />
              </div>

              {languageTasks.length === 0 ? (
                <div className="space-y-3 text-sm" style={{ color: "var(--ink-muted)" }}>
                  <p>No active language tasks linked to your Soul Tree yet.</p>
                  <button
                    type="button"
                    className="sanctuary-btn-ghost text-xs"
                    onClick={() => onNavigate("today")}
                  >
                    Open Dharma
                  </button>
                </div>
              ) : (
                <ul className="space-y-2.5">
                  {languageTasks.map((task) => (
                    <li
                      key={task.id}
                      className="flex items-center justify-between gap-3 border-b pb-2.5 last:border-b-0 last:pb-0"
                      style={{ borderColor: "var(--border-subtle)" }}
                    >
                      <div className="min-w-0">
                        <div className="truncate text-sm font-medium">{task.title}</div>
                        <div className="truncate font-mono text-[11px]" style={{ color: "var(--ink-muted)" }}>
                          {(task.soul_tree_paths ?? []).map((p) => p.path.join("/")).join(", ")}
                        </div>
                      </div>
                      <span className="shrink-0 font-mono text-[11px]" style={{ color: "var(--ink-muted)" }}>
                        {task.kind}
                      </span>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </div>
        </>
      )}
    </section>
  );
}
