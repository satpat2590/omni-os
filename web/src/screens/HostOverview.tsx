import {
  Activity,
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  Cpu,
  Database,
  Layers,
  Plug,
  Plus,
  RefreshCw,
  Server,
  SlidersHorizontal,
  Trash2,
} from "lucide-react";
import { type FormEvent, useCallback, useEffect, useState } from "react";
import { type Connection, can } from "../api/client";
import {
  CLIENT_VERSION,
  type HostCapabilities,
  type HostDomain,
  type HostOverviewData,
  hostApi,
  isVersionBelow,
} from "../api/host";
import type { StudioRoute } from "../components/CommandPalette";
import { platform } from "../platform";

interface Props {
  conn: Connection;
  capabilities: HostCapabilities | null;
  onNavigate: (route: StudioRoute) => void;
  onDomainsChanged: () => void;
  onFlash: (message: string | null) => void;
}

export function HostOverview({ conn, capabilities, onNavigate, onDomainsChanged, onFlash }: Props) {
  const isOwner = can(conn, "manage") && can(conn, "confirm");

  const [overview, setOverview] = useState<HostOverviewData | null | undefined>(undefined);
  const [domains, setDomains] = useState<HostDomain[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState(false);

  const [showAddDomain, setShowAddDomain] = useState(false);
  const [slug, setSlug] = useState("");
  const [name, setName] = useState("");
  const [path, setPath] = useState("");
  const [description, setDescription] = useState("");
  const [savingDomain, setSavingDomain] = useState(false);
  const [removingSlug, setRemovingSlug] = useState<string | null>(null);

  const load = useCallback(async () => {
    setRefreshing(true);
    setError(null);
    try {
      const [ov, doms] = await Promise.all([hostApi.getOverview(conn), hostApi.listDomains(conn)]);
      setOverview(ov);
      setDomains(doms);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load host overview.");
      setOverview((cur) => (cur === undefined ? null : cur));
    } finally {
      setRefreshing(false);
    }
  }, [conn]);

  useEffect(() => {
    void load();
  }, [load]);

  async function handleAddDomain(event: FormEvent) {
    event.preventDefault();
    if (!slug.trim()) return;
    setSavingDomain(true);
    setError(null);
    try {
      const added = await hostApi.addDomain(conn, {
        slug: slug.trim().toLowerCase(),
        ...(name.trim() ? { name: name.trim() } : {}),
        ...(path.trim() ? { path: path.trim() } : {}),
        ...(description.trim() ? { description: description.trim() } : {}),
      });
      onFlash(`Registered domain “${added.name}”.`);
      setSlug("");
      setName("");
      setPath("");
      setDescription("");
      setShowAddDomain(false);
      await load();
      onDomainsChanged();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not register domain.");
    } finally {
      setSavingDomain(false);
    }
  }

  async function handleRemoveDomain(target: HostDomain) {
    setRemovingSlug(target.slug);
    setError(null);
    try {
      await hostApi.removeDomain(conn, target.slug);
      onFlash(`Removed domain “${target.name}”.`);
      await load();
      onDomainsChanged();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not remove domain.");
    } finally {
      setRemovingSlug(null);
    }
  }

  // Only the desktop app ships its own copy of the UI: the web app is always the host's own build.
  const updateRequired = Boolean(
    platform.runtime === "desktop" &&
      capabilities?.min_desktop_version &&
      isVersionBelow(CLIENT_VERSION, capabilities.min_desktop_version),
  );

  const hostUnsupported = overview === null && !error;

  return (
    <section
      aria-labelledby="host-overview-title"
      className="mx-auto max-w-5xl space-y-6 px-5 py-6 pb-24 md:pb-12"
    >
      <div
        className="flex flex-wrap items-end justify-between gap-4 border-b pb-5"
        style={{ borderColor: "var(--border-subtle)" }}
      >
        <div>
          <p className="studio-cap mb-1.5 inline-flex items-center gap-1.5">
            <Server className="h-3 w-3" style={{ color: "var(--lime)" }} aria-hidden="true" />
            <span>{capabilities?.host_name?.trim() || "Omni Host"}</span>
            {capabilities?.host_platform && (
              <span className="sanctuary-pill font-mono text-[10px]">{capabilities.host_platform}</span>
            )}
          </p>
          <h1 id="host-overview-title" className="font-display text-3xl font-semibold tracking-tight">
            Host Overview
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

      {updateRequired && capabilities && (
        <div
          role="status"
          className="flex flex-wrap items-center justify-between gap-3 rounded-lg border px-4 py-3 text-sm"
          style={{
            background: "var(--accent-amber-soft)",
            borderColor: "color-mix(in srgb, var(--accent-amber) 45%, transparent)",
            color: "var(--ink-primary)",
          }}
        >
          <span className="inline-flex items-center gap-2">
            <AlertTriangle
              className="h-4 w-4 shrink-0"
              style={{ color: "var(--accent-amber)" }}
              aria-hidden="true"
            />
            <span>
              This Omni Host recommends client version{" "}
              <strong className="font-mono">v{capabilities.min_desktop_version}</strong> or newer (running{" "}
              <span className="font-mono">v{CLIENT_VERSION}</span>).
            </span>
          </span>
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

      {hostUnsupported ? (
        <div className="sanctuary-card space-y-2 p-6">
          <p className="studio-cap">Legacy Bridge Detected</p>
          <h2 className="font-display text-lg font-semibold">
            Host Gateway API not available on this bridge
          </h2>
          <p className="text-sm" style={{ color: "var(--ink-secondary)" }}>
            Connected to <span className="font-mono">{conn.bridge}</span>. Upgrade your Omni Host to enable
            unified host overview, jobs, Odin settings, and domain summaries. Atma features continue working
            normally.
          </p>
        </div>
      ) : overview === undefined ? (
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          {["a", "b", "c", "d"].map((k) => (
            <div key={k} className="sanctuary-card h-28 animate-pulse p-4" />
          ))}
        </div>
      ) : (
        overview && (
          <>
            {/* Health Metric Grid */}
            <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
              <div className="sanctuary-card flex flex-col justify-between p-4">
                <span className="studio-cap">Release &amp; Commit</span>
                <div className="mt-3">
                  <div className="font-mono text-xl font-semibold" style={{ color: "var(--ink-primary)" }}>
                    {overview.release || "dev"}
                  </div>
                  <div className="mt-1 font-mono text-xs" style={{ color: "var(--ink-muted)" }}>
                    {overview.commit ? overview.commit.slice(0, 10) : "local checkout"}
                  </div>
                </div>
              </div>

              <div className="sanctuary-card flex flex-col justify-between p-4">
                <span className="studio-cap">Web Build Sync</span>
                <div className="mt-3">
                  <div className="flex items-center gap-2">
                    <span
                      className="h-2 w-2 rounded-full"
                      style={{
                        backgroundColor: overview.web_stale ? "var(--accent-amber)" : "var(--lime)",
                      }}
                    />
                    <span className="text-base font-semibold">
                      {overview.web_stale ? "Rebuild needed" : "In sync"}
                    </span>
                  </div>
                  <div className="mt-1 font-mono text-xs" style={{ color: "var(--ink-muted)" }}>
                    {overview.web_build ? overview.web_build.slice(0, 10) : "untracked"}
                  </div>
                </div>
              </div>

              <div className="sanctuary-card flex flex-col justify-between p-4">
                <span className="studio-cap">Database &amp; Core</span>
                <div className="mt-3 space-y-1">
                  <div className="flex items-center gap-2 text-sm font-medium">
                    <Database
                      className="h-3.5 w-3.5"
                      style={{ color: overview.database_ok ? "var(--lime)" : "var(--accent-rose)" }}
                      aria-hidden="true"
                    />
                    <span>{overview.database_ok ? "Database healthy" : "Database offline"}</span>
                  </div>
                  <div className="font-mono text-xs" style={{ color: "var(--ink-muted)" }}>
                    Core: {overview.core_configured ? "configured" : "not configured"}
                  </div>
                </div>
              </div>

              <div className="sanctuary-card flex flex-col justify-between p-4">
                <span className="studio-cap">Monthly Spend &amp; Failures</span>
                <div className="mt-3">
                  <div
                    className="font-mono text-xl font-semibold tabular-nums"
                    style={{ color: "var(--lime)" }}
                  >
                    ${overview.monthly_spend_usd.toFixed(2)}
                  </div>
                  <div
                    className="mt-1 flex items-center gap-2 font-mono text-xs"
                    style={{ color: "var(--ink-muted)" }}
                  >
                    <span>{overview.recent_failures} recent failures</span>
                    <span>·</span>
                    <span>{overview.jobs_count} jobs</span>
                  </div>
                </div>
              </div>
            </div>

            {/* Registered Domains */}
            <section aria-labelledby="domains-panel-title" className="space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <h2 id="domains-panel-title" className="font-display text-lg font-semibold">
                    Registered Domains
                  </h2>
                  <p className="text-xs" style={{ color: "var(--ink-muted)" }}>
                    {overview.domains_count} domain{overview.domains_count === 1 ? "" : "s"} ·{" "}
                    {overview.plugins_enabled} plugin{overview.plugins_enabled === 1 ? "" : "s"} enabled
                  </p>
                </div>
                {isOwner && (
                  <button
                    type="button"
                    className="sanctuary-btn-ghost text-xs"
                    onClick={() => setShowAddDomain((v) => !v)}
                  >
                    <Plus className="h-3.5 w-3.5" aria-hidden="true" />
                    {showAddDomain ? "Cancel" : "Register domain"}
                  </button>
                )}
              </div>

              {isOwner && showAddDomain && (
                <form onSubmit={handleAddDomain} className="sanctuary-card space-y-3 p-4">
                  <div className="grid gap-3 sm:grid-cols-2">
                    <label
                      className="block space-y-1 text-xs font-medium"
                      style={{ color: "var(--ink-secondary)" }}
                    >
                      <span>Slug</span>
                      <input
                        className="sanctuary-input font-mono text-xs"
                        value={slug}
                        onChange={(e) => setSlug(e.target.value)}
                        placeholder="raga"
                        required
                      />
                    </label>
                    <label
                      className="block space-y-1 text-xs font-medium"
                      style={{ color: "var(--ink-secondary)" }}
                    >
                      <span>Display name</span>
                      <input
                        className="sanctuary-input text-xs"
                        value={name}
                        onChange={(e) => setName(e.target.value)}
                        placeholder="Raga"
                      />
                    </label>
                    <label
                      className="block space-y-1 text-xs font-medium"
                      style={{ color: "var(--ink-secondary)" }}
                    >
                      <span>Relative path (optional)</span>
                      <input
                        className="sanctuary-input font-mono text-xs"
                        value={path}
                        onChange={(e) => setPath(e.target.value)}
                        placeholder="raga"
                      />
                    </label>
                    <label
                      className="block space-y-1 text-xs font-medium"
                      style={{ color: "var(--ink-secondary)" }}
                    >
                      <span>Description</span>
                      <input
                        className="sanctuary-input text-xs"
                        value={description}
                        onChange={(e) => setDescription(e.target.value)}
                        placeholder="Domain purpose"
                      />
                    </label>
                  </div>
                  <div className="flex justify-end">
                    <button
                      type="submit"
                      className="sanctuary-btn-primary text-xs"
                      disabled={savingDomain || !slug.trim()}
                    >
                      {savingDomain ? "Registering…" : "Save domain"}
                    </button>
                  </div>
                </form>
              )}

              <ul className="grid gap-2.5 sm:grid-cols-2">
                {(domains ?? []).map((dom) => (
                  <li key={dom.slug} className="sanctuary-card flex items-start justify-between gap-3 p-4">
                    <div className="min-w-0 space-y-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <Layers
                          className="h-4 w-4 shrink-0"
                          style={{ color: "var(--lime)" }}
                          aria-hidden="true"
                        />
                        <span className="font-semibold">{dom.name}</span>
                        <span className="sanctuary-pill font-mono text-[10px]">{dom.slug}</span>
                        {dom.builtin && (
                          <span
                            className="sanctuary-pill font-mono text-[10px]"
                            style={{
                              background: "var(--surface-active)",
                              borderColor: "color-mix(in srgb, var(--lime) 40%, transparent)",
                              color: "var(--lime)",
                            }}
                          >
                            built-in
                          </span>
                        )}
                      </div>
                      {dom.description && (
                        <p className="text-xs" style={{ color: "var(--ink-secondary)" }}>
                          {dom.description}
                        </p>
                      )}
                      <div
                        className="flex flex-wrap items-center gap-2 font-mono text-[11px]"
                        style={{ color: "var(--ink-muted)" }}
                      >
                        <span>
                          {dom.job_count} job{dom.job_count === 1 ? "" : "s"}
                        </span>
                        <span>·</span>
                        <span>{dom.status}</span>
                        {dom.desktop_bundle_id && (
                          <>
                            <span>·</span>
                            <span>{dom.desktop_bundle_id}</span>
                          </>
                        )}
                      </div>
                    </div>

                    <div className="flex shrink-0 items-center gap-1.5">
                      {(dom.slug === "atma" || dom.slug === "raga" || dom.slug === "bhasa") && (
                        <button
                          type="button"
                          className="sanctuary-btn-ghost px-2.5 py-1 text-xs"
                          onClick={() =>
                            onNavigate(dom.slug === "raga" ? "raga" : dom.slug === "bhasa" ? "bhasa" : "tree")
                          }
                        >
                          Open
                        </button>
                      )}
                      {isOwner && !dom.builtin && (
                        <button
                          type="button"
                          aria-label={`Remove domain ${dom.slug}`}
                          disabled={removingSlug === dom.slug}
                          onClick={() => void handleRemoveDomain(dom)}
                          className="sanctuary-btn-danger px-2.5 py-1 text-xs"
                        >
                          <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                        </button>
                      )}
                    </div>
                  </li>
                ))}
              </ul>
            </section>

            {/* Quick Links */}
            <section aria-label="Host quick links" className="space-y-3">
              <div className="studio-cap">Host Workspaces</div>
              <div className="grid gap-2.5 sm:grid-cols-2 lg:grid-cols-4">
                {[
                  {
                    route: "host-jobs" as const,
                    title: "Jobs & Ledger",
                    desc: `${overview.jobs_count} scheduled jobs`,
                    icon: Activity,
                  },
                  {
                    route: "plugins" as const,
                    title: "Plugins",
                    desc: `${overview.plugins_enabled} active streams`,
                    icon: Plug,
                  },
                  {
                    route: "host-classifier" as const,
                    title: "Odin",
                    desc: "Dharma classification & budget",
                    icon: Cpu,
                  },
                  {
                    route: "settings" as const,
                    title: "Settings & Access",
                    desc: "Accounts, guides & theme",
                    icon: SlidersHorizontal,
                  },
                ].map(({ route, title, desc, icon: Icon }) => (
                  <button
                    key={route}
                    type="button"
                    onClick={() => onNavigate(route)}
                    className="sanctuary-card sanctuary-card-interactive flex items-center justify-between gap-3 p-4 text-left"
                  >
                    <div className="min-w-0">
                      <div className="flex items-center gap-2 text-sm font-semibold">
                        <Icon className="h-4 w-4" style={{ color: "var(--lime)" }} aria-hidden="true" />
                        <span>{title}</span>
                      </div>
                      <p className="mt-1 text-xs" style={{ color: "var(--ink-muted)" }}>
                        {desc}
                      </p>
                    </div>
                    <ArrowRight
                      className="h-4 w-4 shrink-0"
                      style={{ color: "var(--ink-muted)" }}
                      aria-hidden="true"
                    />
                  </button>
                ))}
              </div>
            </section>

            <div className="flex items-center gap-2 font-mono text-xs" style={{ color: "var(--ink-muted)" }}>
              <CheckCircle2 className="h-3.5 w-3.5" style={{ color: "var(--lime)" }} aria-hidden="true" />
              <span>Gateway: {conn.bridge}</span>
            </div>
          </>
        )
      )}
    </section>
  );
}
