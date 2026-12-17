import { Activity, Play, RefreshCw } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { type Connection, can } from "../api/client";
import { type HostJob, type HostLedgerEntry, hostApi } from "../api/host";

interface Props {
  conn: Connection;
  onFlash: (message: string | null) => void;
}

function statusPillStyle(status: string | null | undefined): React.CSSProperties {
  const s = (status ?? "").toLowerCase();
  if (s === "ok" || s === "success" || s === "completed" || s === "succeeded") {
    return {
      background: "var(--surface-active)",
      borderColor: "color-mix(in srgb, var(--lime) 45%, transparent)",
      color: "var(--lime)",
    };
  }
  if (s === "running" || s === "queued" || s === "started") {
    return {
      background: "var(--accent-sapphire-soft)",
      borderColor: "color-mix(in srgb, var(--accent-sapphire) 45%, transparent)",
      color: "var(--accent-sapphire)",
    };
  }
  if (s === "failed" || s === "error" || s === "timeout") {
    return {
      background: "var(--accent-rose-soft)",
      borderColor: "color-mix(in srgb, var(--accent-rose) 45%, transparent)",
      color: "var(--accent-rose)",
    };
  }
  return {
    background: "var(--surface-2)",
    borderColor: "var(--border-subtle)",
    color: "var(--ink-muted)",
  };
}

function formatDuration(ms: number | null | undefined): string {
  if (ms === null || ms === undefined) return "—";
  if (ms < 1000) return `${Math.round(ms)}ms`;
  const sec = ms / 1000;
  if (sec < 60) return `${sec.toFixed(1)}s`;
  const mins = Math.floor(sec / 60);
  const rem = Math.round(sec % 60);
  return `${mins}m ${rem}s`;
}

function formatCost(cost: number | null | undefined): string {
  if (cost === null || cost === undefined) return "$0.000";
  return `$${cost.toFixed(3)}`;
}

function formatTimestamp(iso: string | null | undefined): string {
  if (!iso) return "Never";
  const ts = Date.parse(iso);
  if (Number.isNaN(ts)) return iso;
  return new Date(ts).toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function HostJobs({ conn, onFlash }: Props) {
  const isOwner = can(conn, "manage") && can(conn, "confirm");

  const [jobs, setJobs] = useState<HostJob[] | null | undefined>(undefined);
  const [ledger, setLedger] = useState<HostLedgerEntry[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const [runningJob, setRunningJob] = useState<string | null>(null);

  const load = useCallback(async () => {
    setRefreshing(true);
    setError(null);
    try {
      const [j, l] = await Promise.all([hostApi.listJobs(conn), hostApi.listLedger(conn, 50)]);
      setJobs(j);
      setLedger(l);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load host jobs.");
      setJobs((cur) => (cur === undefined ? null : cur));
    } finally {
      setRefreshing(false);
    }
  }, [conn]);

  useEffect(() => {
    void load();
  }, [load]);

  async function handleRun(jobName: string) {
    setRunningJob(jobName);
    setError(null);
    try {
      const res = await hostApi.runJob(conn, jobName);
      onFlash(res.detail ? `Job “${jobName}”: ${res.detail}` : `Triggered job “${jobName}” (${res.status}).`);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : `Could not run job ${jobName}.`);
    } finally {
      setRunningJob(null);
    }
  }

  const hostUnsupported = jobs === null && !error;

  return (
    <section
      aria-labelledby="host-jobs-title"
      className="mx-auto max-w-5xl space-y-6 px-5 py-6 pb-24 md:pb-12"
    >
      <div
        className="flex flex-wrap items-end justify-between gap-4 border-b pb-5"
        style={{ borderColor: "var(--border-subtle)" }}
      >
        <div>
          <p className="studio-cap mb-1.5 inline-flex items-center gap-1.5">
            <Activity className="h-3 w-3" style={{ color: "var(--lime)" }} aria-hidden="true" />
            Omni Host
          </p>
          <h1 id="host-jobs-title" className="font-display text-3xl font-semibold tracking-tight">
            Jobs &amp; Ledger
          </h1>
        </div>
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

      {hostUnsupported ? (
        <div className="sanctuary-card p-6 text-sm" style={{ color: "var(--ink-secondary)" }}>
          Jobs and ledger endpoints are not available on this bridge version.
        </div>
      ) : jobs === undefined ? (
        <div className="space-y-3">
          <div className="sanctuary-card h-24 animate-pulse" />
          <div className="sanctuary-card h-48 animate-pulse" />
        </div>
      ) : (
        <>
          {/* Registered Jobs */}
          <section aria-labelledby="registered-jobs-heading" className="space-y-3">
            <h2 id="registered-jobs-heading" className="studio-cap">
              Registered Jobs ({jobs?.length ?? 0})
            </h2>

            {!jobs || jobs.length === 0 ? (
              <div className="sanctuary-card p-5 text-sm" style={{ color: "var(--ink-secondary)" }}>
                No scheduled host jobs registered yet.
              </div>
            ) : (
              <ul className="space-y-2">
                {jobs.map((job) => (
                  <li
                    key={job.name}
                    className="sanctuary-card flex flex-col gap-3 p-4 sm:flex-row sm:items-center sm:justify-between"
                  >
                    <div className="min-w-0 space-y-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-semibold">{job.name}</span>
                        <span className="sanctuary-pill font-mono text-[10px]">{job.domain}</span>
                        <span
                          className="sanctuary-pill font-mono text-[10px]"
                          style={statusPillStyle(job.last_status)}
                        >
                          {job.last_status ?? "never run"}
                        </span>
                        {!job.enabled && <span className="sanctuary-pill font-mono text-[10px]">paused</span>}
                      </div>
                      <div
                        className="flex flex-wrap items-center gap-x-3 gap-y-1 font-mono text-xs"
                        style={{ color: "var(--ink-muted)" }}
                      >
                        <span>{job.schedule || "manual"}</span>
                        <span>·</span>
                        <span>{job.harness}</span>
                        <span>·</span>
                        <span className="tabular-nums">
                          {job.monthly_usd != null
                            ? `budget $${job.monthly_usd.toFixed(2)}/mo`
                            : "no budget cap"}
                        </span>
                        <span>·</span>
                        <span>last: {formatTimestamp(job.last_run_at)}</span>
                      </div>
                    </div>

                    {isOwner && (
                      <button
                        type="button"
                        className="sanctuary-btn-primary shrink-0 px-3 py-1.5 text-xs"
                        disabled={runningJob === job.name}
                        onClick={() => void handleRun(job.name)}
                        aria-label={`Run ${job.name} now`}
                      >
                        <Play className="h-3.5 w-3.5" aria-hidden="true" />
                        {runningJob === job.name ? "Running…" : "Run now"}
                      </button>
                    )}
                  </li>
                ))}
              </ul>
            )}
          </section>

          {/* Run Ledger Table */}
          <section aria-labelledby="run-ledger-heading" className="space-y-3">
            <h2 id="run-ledger-heading" className="studio-cap">
              Run Ledger ({ledger?.length ?? 0})
            </h2>

            {!ledger || ledger.length === 0 ? (
              <div className="sanctuary-card p-5 text-sm" style={{ color: "var(--ink-secondary)" }}>
                No ledger runs recorded yet.
              </div>
            ) : (
              <div className="sanctuary-card overflow-x-auto">
                <table className="w-full border-collapse text-left text-xs">
                  <thead>
                    <tr className="border-b" style={{ borderColor: "var(--border-subtle)" }}>
                      <th className="studio-cap px-4 py-3 font-medium">Job</th>
                      <th className="studio-cap px-3 py-3 font-medium">Status</th>
                      <th className="studio-cap px-3 py-3 font-medium">Started</th>
                      <th className="studio-cap px-3 py-3 text-right font-medium">Duration</th>
                      <th className="studio-cap px-3 py-3 text-right font-medium">Cost</th>
                      <th className="studio-cap px-4 py-3 font-medium">Summary</th>
                    </tr>
                  </thead>
                  <tbody>
                    {ledger.map((row) => (
                      <tr
                        key={String(row.id)}
                        className="border-b last:border-b-0"
                        style={{ borderColor: "var(--border-subtle)" }}
                      >
                        <td className="px-4 py-2.5">
                          <div className="font-medium" style={{ color: "var(--ink-primary)" }}>
                            {row.job_name}
                          </div>
                          <div className="font-mono text-[11px]" style={{ color: "var(--ink-muted)" }}>
                            {row.domain}
                          </div>
                        </td>
                        <td className="px-3 py-2.5">
                          <span
                            className="sanctuary-pill font-mono text-[10px]"
                            style={statusPillStyle(row.status)}
                          >
                            {row.status}
                          </span>
                        </td>
                        <td
                          className="whitespace-nowrap px-3 py-2.5 font-mono tabular-nums"
                          style={{ color: "var(--ink-secondary)" }}
                        >
                          {formatTimestamp(row.started_at)}
                        </td>
                        <td
                          className="whitespace-nowrap px-3 py-2.5 text-right font-mono tabular-nums"
                          style={{ color: "var(--ink-primary)" }}
                        >
                          {formatDuration(row.duration_ms)}
                        </td>
                        <td
                          className="whitespace-nowrap px-3 py-2.5 text-right font-mono tabular-nums"
                          style={{ color: "var(--lime)" }}
                        >
                          {formatCost(row.cost_usd)}
                        </td>
                        <td
                          className="max-w-xs truncate px-4 py-2.5"
                          style={{ color: "var(--ink-secondary)" }}
                          title={row.summary ?? ""}
                        >
                          {row.summary || "—"}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        </>
      )}
    </section>
  );
}
