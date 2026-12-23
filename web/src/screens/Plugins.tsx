import { Activity, Plug, RefreshCw, Save, ShieldCheck } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { api, type Connection, type PluginConfig, type PluginContract } from "../api/client";

interface Props {
  conn: Connection;
  canManage: boolean;
  onFlash: (message: string | null) => void;
  embedded?: boolean;
}

const REFRESH_PERIODS = [
  { value: "every 5m", label: "Every 5 minutes" },
  { value: "every 15m", label: "Every 15 minutes" },
  { value: "every 1h", label: "Every hour" },
  { value: "every 6h", label: "Every 6 hours" },
  { value: "every 24h", label: "Once a day" },
];

function healthLabel(status: string | null | undefined): string {
  if (!status) return "Not checked yet";
  if (status === "ok") return "Healthy";
  if (status === "auth_missing") return "Credentials needed";
  if (status === "auth_expired") return "Reconnect needed";
  if (status === "rate_limited") return "Rate limited";
  if (status === "unreachable") return "Unreachable";
  if (status === "not_configured") return "Not connected";
  if (status === "error" || status === "degraded") return "Needs attention";
  return status;
}

function when(value: string | null | undefined): string | null {
  const at = value ? new Date(value) : null;
  if (!at || Number.isNaN(at.getTime())) return null;
  return at.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

function healthStyle(status: string | null | undefined): React.CSSProperties {
  if (status === "ok") {
    return {
      background: "var(--accent-emerald-soft)",
      borderColor: "color-mix(in srgb, var(--accent-emerald) 45%, transparent)",
      color: "var(--accent-emerald)",
    };
  }
  if (status === "auth_missing" || status === "auth_expired" || status === "rate_limited") {
    return {
      background: "var(--accent-amber-soft)",
      borderColor: "color-mix(in srgb, var(--accent-amber) 45%, transparent)",
      color: "var(--accent-amber)",
    };
  }
  if (status === "unreachable" || status === "error" || status === "degraded") {
    return {
      background: "var(--accent-rose-soft)",
      borderColor: "color-mix(in srgb, var(--accent-rose) 45%, transparent)",
      color: "var(--accent-rose)",
    };
  }
  return {
    background: "var(--surface-2)",
    borderColor: "var(--border-subtle)",
    color: "var(--ink-secondary)",
  };
}

function PluginCard({
  plugin,
  contract,
  canManage,
  conn,
  onUpdated,
  onFlash,
}: {
  plugin: PluginConfig;
  contract?: PluginContract;
  canManage: boolean;
  conn: Connection;
  onUpdated: (updated: PluginConfig) => void;
  onFlash: (message: string | null) => void;
}) {
  const [selectedStreams, setSelectedStreams] = useState<string[]>(plugin.streams);
  const [schedule, setSchedule] = useState<string>(
    plugin.poll_schedule ?? (contract?.default_pull?.poll_schedule as string | undefined) ?? "every 15m",
  );
  const [busy, setBusy] = useState(false);
  const [checking, setChecking] = useState(false);

  useEffect(() => {
    setSelectedStreams(plugin.streams);
    if (plugin.poll_schedule) setSchedule(plugin.poll_schedule);
  }, [plugin.streams, plugin.poll_schedule]);

  const contractStreams = contract?.streams ?? [];
  const streamItems =
    contractStreams.length > 0
      ? contractStreams.map((s) => ({
          name: String(s.stream ?? ""),
          description: typeof s.description === "string" ? s.description : "",
        }))
      : plugin.streams.map((name) => ({ name, description: "" }));

  const toggleStream = (stream: string) => {
    setSelectedStreams((cur) => (cur.includes(stream) ? cur.filter((s) => s !== stream) : [...cur, stream]));
  };

  const toggleEnabled = async () => {
    setBusy(true);
    try {
      const updated = plugin.enabled
        ? await api.disablePlugin(conn, plugin.plugin_id)
        : await api.enablePlugin(conn, plugin.plugin_id);
      onUpdated(updated);
      onFlash(`${plugin.display_name} ${updated.enabled ? "enabled" : "disabled"}.`);
    } catch (err) {
      onFlash((err as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const saveSettings = async () => {
    if (selectedStreams.length === 0) {
      onFlash("Select at least one data stream before saving.");
      return;
    }
    setBusy(true);
    try {
      const updated = await api.configurePlugin(conn, plugin.plugin_id, {
        streams: selectedStreams,
        poll_schedule: schedule,
      });
      onUpdated(updated);
      onFlash(`Saved ${plugin.display_name} settings.`);
    } catch (err) {
      onFlash((err as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const runHealth = async () => {
    setChecking(true);
    try {
      const res = await api.checkPluginHealth(conn, plugin.plugin_id);
      onUpdated({
        ...plugin,
        last_health_status: res.status,
        last_health_detail: res.detail ?? null,
        last_health_at: res.checked_at,
      });
      onFlash(`${plugin.display_name} health: ${healthLabel(res.status)}.`);
    } catch (err) {
      onFlash((err as Error).message);
    } finally {
      setChecking(false);
    }
  };

  // Omni core polls these, with its own streams and schedule. Atma can only show them.
  const managedByOmni = plugin.managed_by === "omni";
  const locked = !canManage || busy || managedByOmni;
  const lastSync = when(plugin.last_sync_at);
  const authConfigured = Boolean((plugin.auth as { configured?: boolean } | undefined)?.configured);
  const scheduleOptions = REFRESH_PERIODS.some((p) => p.value === schedule)
    ? REFRESH_PERIODS
    : [{ value: schedule, label: schedule }, ...REFRESH_PERIODS];

  return (
    <article className="sanctuary-card space-y-4 p-5" aria-label={plugin.display_name}>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0 space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="font-display text-lg font-semibold" style={{ color: "var(--ink-primary)" }}>
              {plugin.display_name}
            </h3>
            {plugin.dokim_registered && (
              <span className="sanctuary-pill text-[11px]">
                <ShieldCheck
                  className="h-3 w-3"
                  style={{ color: "var(--accent-emerald)" }}
                  aria-hidden="true"
                />
                Dokim verifier
              </span>
            )}
          </div>
          {plugin.description && (
            <p className="text-sm leading-relaxed" style={{ color: "var(--ink-secondary)" }}>
              {plugin.description}
            </p>
          )}
        </div>

        <button
          type="button"
          className={
            plugin.enabled
              ? "sanctuary-btn-primary px-3.5 py-1.5 text-xs"
              : "sanctuary-btn-ghost px-3.5 py-1.5 text-xs"
          }
          disabled={locked}
          onClick={toggleEnabled}
          aria-pressed={plugin.enabled}
        >
          {plugin.enabled ? "Enabled" : "Disabled"}
        </button>
      </div>

      <dl className="grid gap-2 text-xs sm:grid-cols-[max-content_1fr] sm:gap-x-5 sm:gap-y-2.5">
        <dt className="font-medium" style={{ color: "var(--ink-muted)" }}>
          Status
        </dt>
        <dd className="flex flex-wrap items-center gap-2">
          <span
            data-testid={`health-badge-${plugin.plugin_id}`}
            className="sanctuary-pill"
            style={healthStyle(plugin.last_health_status)}
          >
            <Activity className="h-3 w-3" aria-hidden="true" />
            {healthLabel(plugin.last_health_status)}
          </span>
          {plugin.last_health_detail && (
            <span style={{ color: "var(--ink-secondary)" }}>{plugin.last_health_detail}</span>
          )}
        </dd>
        <dt className="font-medium" style={{ color: "var(--ink-muted)" }}>
          Credentials
        </dt>
        <dd style={{ color: "var(--ink-secondary)" }}>
          {authConfigured ? "Configured on host" : "Not configured on host"}
        </dd>
        {lastSync && (
          <>
            <dt className="font-medium" style={{ color: "var(--ink-muted)" }}>
              Last sync
            </dt>
            <dd style={{ color: "var(--ink-secondary)" }}>
              {lastSync}
              {plugin.last_sync_status === "failed" ? " (failed)" : ""}
            </dd>
          </>
        )}
        {managedByOmni && (
          <>
            <dt className="font-medium" style={{ color: "var(--ink-muted)" }}>
              Managed by
            </dt>
            <dd style={{ color: "var(--ink-secondary)" }}>
              Omni, on your host. Change it there with <code>omni plugin</code>.
            </dd>
          </>
        )}
      </dl>

      <fieldset
        disabled={locked}
        className="space-y-2 rounded-xl p-3.5"
        style={{
          background: "var(--surface-2)",
          border: "1px solid var(--border-subtle)",
        }}
      >
        <legend
          className="px-1 text-xs font-semibold uppercase tracking-wider"
          style={{ color: "var(--ink-secondary)" }}
        >
          Data streams
        </legend>
        <div className="space-y-2">
          {streamItems.map((item) => (
            <label
              key={item.name}
              className="flex cursor-pointer items-start gap-2.5 text-sm"
              style={{ color: "var(--ink-primary)" }}
            >
              <input
                type="checkbox"
                className="mt-1 h-4 w-4 shrink-0 rounded accent-emerald-400"
                checked={selectedStreams.includes(item.name)}
                onChange={() => toggleStream(item.name)}
              />
              <span>
                <strong className="font-medium">{item.name}</strong>
                {item.description ? (
                  <span style={{ color: "var(--ink-secondary)" }}> — {item.description}</span>
                ) : null}
              </span>
            </label>
          ))}
        </div>
      </fieldset>

      <div className="flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
        <label
          className="block space-y-1.5 text-xs font-medium sm:w-56"
          style={{ color: "var(--ink-secondary)" }}
        >
          <span>Refresh period</span>
          <select
            className="sanctuary-input text-sm"
            aria-label={`${plugin.display_name} refresh period`}
            value={schedule}
            disabled={locked}
            onChange={(e) => setSchedule(e.target.value)}
          >
            {scheduleOptions.map((opt) => (
              <option key={opt.value} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </select>
        </label>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            className="sanctuary-btn-primary px-3.5 py-1.5 text-xs"
            disabled={locked}
            onClick={saveSettings}
          >
            <Save className="h-3.5 w-3.5" />
            Save settings
          </button>
          <button
            type="button"
            className="sanctuary-btn-ghost px-3.5 py-1.5 text-xs"
            disabled={!canManage || checking}
            onClick={runHealth}
          >
            <RefreshCw className={`h-3.5 w-3.5 ${checking ? "animate-spin" : ""}`} />
            {checking ? "Checking..." : "Check health"}
          </button>
        </div>
      </div>
    </article>
  );
}

export function Plugins({ conn, canManage, onFlash, embedded = false }: Props) {
  const [plugins, setPlugins] = useState<PluginConfig[] | null>(null);
  const [contracts, setContracts] = useState<Record<string, PluginContract>>({});
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const [pluginList, contractList] = await Promise.all([
        api.listPlugins(conn),
        api.listPluginContracts(conn).catch(() => [] as PluginContract[]),
      ]);
      setPlugins(pluginList);
      setContracts(Object.fromEntries(contractList.map((c) => [c.plugin_id, c])));
      setError(null);
    } catch (err) {
      setError((err as Error).message);
    }
  }, [conn]);

  useEffect(() => {
    load();
  }, [load]);

  const handleUpdated = (updated: PluginConfig) => {
    setPlugins((cur) =>
      cur ? cur.map((p) => (p.plugin_id === updated.plugin_id ? updated : p)) : [updated],
    );
  };

  return (
    <section
      aria-labelledby="plugins-title"
      className={embedded ? "space-y-4" : "mx-auto max-w-4xl space-y-5 px-4 py-6 pb-24 sm:px-6 md:pb-12"}
    >
      <div className="space-y-1">
        {embedded ? (
          <div className="flex items-center gap-2">
            <Plug className="h-4 w-4" style={{ color: "var(--accent-emerald)" }} aria-hidden="true" />
            <h2 id="plugins-title" className="font-display text-xl font-semibold">
              Plugins
            </h2>
          </div>
        ) : (
          <h1 id="plugins-title" className="font-display text-3xl font-semibold tracking-tight">
            Plugins
          </h1>
        )}
        <p className="text-sm" style={{ color: "var(--ink-secondary)" }}>
          Choose which data streams to sync and how often to refresh. Credentials stay private on your host.
        </p>
      </div>

      {!canManage && (
        <p
          className="rounded-xl px-4 py-3 text-sm"
          role="status"
          style={{
            background: "var(--surface-2)",
            border: "1px solid var(--border-subtle)",
            color: "var(--ink-secondary)",
          }}
        >
          Read-only connection: re-pair with manage permission to change plugin settings.
        </p>
      )}

      {error && (
        <p
          className="rounded-xl px-4 py-3 text-sm"
          role="alert"
          style={{
            background: "var(--accent-rose-soft)",
            border: "1px solid color-mix(in srgb, var(--accent-rose) 38%, transparent)",
            color: "var(--accent-rose)",
          }}
        >
          {error}
        </p>
      )}

      {!plugins && !error && (
        <p className="text-sm" style={{ color: "var(--ink-muted)" }}>
          Loading plugins...
        </p>
      )}

      {plugins && plugins.length === 0 && (
        <div className="sanctuary-card p-6 text-center text-sm" style={{ color: "var(--ink-secondary)" }}>
          No plugins are registered on this bridge yet.
        </div>
      )}

      <div className="space-y-4">
        {plugins?.map((plugin) => (
          <PluginCard
            key={plugin.plugin_id}
            plugin={plugin}
            contract={contracts[plugin.plugin_id]}
            canManage={canManage}
            conn={conn}
            onUpdated={handleUpdated}
            onFlash={onFlash}
          />
        ))}
      </div>
    </section>
  );
}
