import { useCallback, useEffect, useState } from "react";
import { api, type Connection, type PluginConfig, type PluginContract } from "../api/client";

interface Props {
  conn: Connection;
  canManage: boolean;
  onFlash: (message: string | null) => void;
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
  return status;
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

  const authConfigured = Boolean((plugin.auth as { configured?: boolean } | undefined)?.configured);
  const scheduleOptions = REFRESH_PERIODS.some((p) => p.value === schedule)
    ? REFRESH_PERIODS
    : [{ value: schedule, label: schedule }, ...REFRESH_PERIODS];

  return (
    <article className="card" aria-label={plugin.display_name}>
      <div className="row" style={{ justifyContent: "space-between", alignItems: "center" }}>
        <div>
          <h2>{plugin.display_name}</h2>
          {plugin.description && <p className="muted">{plugin.description}</p>}
        </div>
        <button
          type="button"
          className={plugin.enabled ? "primary" : "quiet"}
          disabled={!canManage || busy}
          onClick={toggleEnabled}
          aria-pressed={plugin.enabled}
        >
          {plugin.enabled ? "Enabled" : "Disabled"}
        </button>
      </div>

      <dl className="facts">
        <dt>Status</dt>
        <dd>
          <span data-testid={`health-badge-${plugin.plugin_id}`}>
            {healthLabel(plugin.last_health_status)}
          </span>
          {plugin.last_health_detail ? ` — ${plugin.last_health_detail}` : ""}
        </dd>
        <dt>Credentials</dt>
        <dd>{authConfigured ? "Configured on host" : "Not configured (stored in ~/.config/omni/*.env)"}</dd>
      </dl>

      <fieldset disabled={!canManage || busy}>
        <legend>Data streams</legend>
        {streamItems.map((item) => (
          <label key={item.name} className="check">
            <input
              type="checkbox"
              checked={selectedStreams.includes(item.name)}
              onChange={() => toggleStream(item.name)}
            />
            <span>
              <strong>{item.name}</strong>
              {item.description ? ` — ${item.description}` : ""}
            </span>
          </label>
        ))}
      </fieldset>

      <label>
        Refresh period
        <select
          aria-label={`${plugin.display_name} refresh period`}
          value={schedule}
          disabled={!canManage || busy}
          onChange={(e) => setSchedule(e.target.value)}
        >
          {scheduleOptions.map((opt) => (
            <option key={opt.value} value={opt.value}>
              {opt.label}
            </option>
          ))}
        </select>
      </label>

      <div className="row">
        <button type="button" className="primary" disabled={!canManage || busy} onClick={saveSettings}>
          Save settings
        </button>
        <button type="button" disabled={!canManage || checking} onClick={runHealth}>
          {checking ? "Checking..." : "Check health"}
        </button>
      </div>
    </article>
  );
}

export function Plugins({ conn, canManage, onFlash }: Props) {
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
    <section aria-labelledby="plugins-title">
      <h1 id="plugins-title">Plugins</h1>
      <p className="muted">
        Choose which data streams to sync and how often to refresh. Credentials stay private on your host.
      </p>
      {!canManage && (
        <p className="banner" role="status">
          Read-only connection: re-pair with manage permission to change plugin settings.
        </p>
      )}
      {error && (
        <p className="banner error" role="alert">
          {error}
        </p>
      )}
      {!plugins && !error && <p className="muted">Loading plugins...</p>}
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
    </section>
  );
}
