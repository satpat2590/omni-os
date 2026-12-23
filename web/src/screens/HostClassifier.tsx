import { CheckCircle2, Cpu, KeyRound, Save } from "lucide-react";
import { type FormEvent, useCallback, useEffect, useState } from "react";
import { type Connection, can } from "../api/client";
import { type ClassifierMode, type HostClassifierConfig, hostApi } from "../api/host";

interface Props {
  conn: Connection;
  onFlash: (message: string | null) => void;
}

const MODES: Array<{ value: ClassifierMode; label: string; desc: string }> = [
  { value: "static", label: "Static", desc: "Zero-cost deterministic rules and lexical matching only." },
  { value: "local", label: "Local", desc: "On-device local model with no external API calls." },
  { value: "hybrid", label: "Hybrid", desc: "Local fast path with fallback to the configured provider." },
  {
    value: "api",
    label: "API",
    desc: "Remote LLM classifier using the configured provider endpoint and secret.",
  },
];

export function HostClassifier({ conn, onFlash }: Props) {
  const isOwner = can(conn, "manage") && can(conn, "confirm");

  const [config, setConfig] = useState<HostClassifierConfig | null | undefined>(undefined);
  const [mode, setMode] = useState<ClassifierMode>("static");
  const [provider, setProvider] = useState("");
  const [endpoint, setEndpoint] = useState("");
  const [model, setModel] = useState("");
  const [maxCalls, setMaxCalls] = useState("10");
  const [shareGrowthContext, setShareGrowthContext] = useState(false);
  const [apiKey, setApiKey] = useState("");
  const [clearApiKey, setClearApiKey] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const cfg = await hostApi.getClassifier(conn);
      setConfig(cfg);
      if (cfg) {
        setMode(cfg.mode);
        setProvider(cfg.provider ?? "");
        setEndpoint(cfg.endpoint ?? "");
        setModel(cfg.model ?? "");
        setMaxCalls(String(cfg.max_calls_per_pass ?? 10));
        setShareGrowthContext(Boolean(cfg.share_growth_context));
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load classifier configuration.");
      setConfig((cur) => (cur === undefined ? null : cur));
    }
  }, [conn]);

  useEffect(() => {
    void load();
  }, [load]);

  async function handleSave(event: FormEvent) {
    event.preventDefault();
    setSaving(true);
    setError(null);
    try {
      const input: Parameters<typeof hostApi.updateClassifier>[1] = {
        mode,
        provider: provider.trim(),
        endpoint: endpoint.trim(),
        model: model.trim(),
        max_calls_per_pass: Math.max(1, Math.min(100, Number.parseInt(maxCalls, 10) || 1)),
        share_growth_context: shareGrowthContext,
      };
      if (apiKey.trim()) input.api_key = apiKey.trim();
      else if (clearApiKey) input.clear_api_key = true;
      const updated = await hostApi.updateClassifier(conn, input);
      setConfig(updated);
      setMode(updated.mode);
      setProvider(updated.provider);
      setEndpoint(updated.endpoint);
      setModel(updated.model);
      setMaxCalls(String(updated.max_calls_per_pass));
      setShareGrowthContext(updated.share_growth_context);
      setApiKey("");
      setClearApiKey(false);
      onFlash(`Saved classifier settings (${updated.mode}).`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not update classifier settings.");
    } finally {
      setSaving(false);
    }
  }

  const hostUnsupported = config === null && !error;

  return (
    <section
      aria-labelledby="host-classifier-title"
      className="mx-auto max-w-4xl space-y-6 px-5 py-6 pb-24 md:pb-12"
    >
      <div
        className="flex flex-wrap items-end justify-between gap-4 border-b pb-5"
        style={{ borderColor: "var(--border-subtle)" }}
      >
        <div>
          <p className="studio-cap mb-1.5 inline-flex items-center gap-1.5">
            <Cpu className="h-3 w-3" style={{ color: "var(--lime)" }} aria-hidden="true" />
            Omni Host
          </p>
          <h1 id="host-classifier-title" className="font-display text-3xl font-semibold tracking-tight">
            Classifier
          </h1>
        </div>

        {config && (
          <span
            className="sanctuary-pill font-mono text-[11px]"
            style={
              config.api_key_configured
                ? {
                    background: "var(--surface-active)",
                    borderColor: "color-mix(in srgb, var(--lime) 45%, transparent)",
                    color: "var(--lime)",
                  }
                : undefined
            }
          >
            {config.api_key_configured ? (
              <CheckCircle2 className="h-3.5 w-3.5" aria-hidden="true" />
            ) : (
              <KeyRound className="h-3.5 w-3.5" aria-hidden="true" />
            )}
            {config.api_key_configured ? "API key configured" : "No API key configured"}
          </span>
        )}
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
          Classifier configuration endpoints are not available on this bridge version.
        </div>
      ) : config === undefined ? (
        <div className="sanctuary-card h-64 animate-pulse" />
      ) : (
        <form onSubmit={handleSave} className="sanctuary-card space-y-6 p-5 sm:p-6">
          {/* Mode selector */}
          <fieldset className="space-y-2.5" disabled={!isOwner || saving}>
            <legend className="studio-cap">Classification Mode</legend>
            <div className="grid gap-2.5 sm:grid-cols-2">
              {MODES.map((m) => {
                const active = mode === m.value;
                return (
                  <button
                    key={m.value}
                    type="button"
                    aria-pressed={active}
                    disabled={!isOwner || saving}
                    onClick={() => setMode(m.value)}
                    className="rounded-lg border p-3.5 text-left transition-colors"
                    style={{
                      background: active ? "var(--surface-active)" : "var(--surface-2)",
                      borderColor: active ? "var(--lime)" : "var(--border-subtle)",
                    }}
                  >
                    <div
                      className="text-sm font-semibold"
                      style={{ color: active ? "var(--lime)" : "var(--ink-primary)" }}
                    >
                      {m.label}
                    </div>
                    <div className="mt-1 text-xs" style={{ color: "var(--ink-muted)" }}>
                      {m.desc}
                    </div>
                  </button>
                );
              })}
            </div>
          </fieldset>

          {/* Provider, endpoint, budget */}
          <div className="grid gap-4 sm:grid-cols-2">
            <label
              className="block space-y-1.5 text-xs font-medium"
              style={{ color: "var(--ink-secondary)" }}
            >
              <span>Provider</span>
              <input
                className="sanctuary-input font-mono text-xs"
                value={provider}
                onChange={(e) => setProvider(e.target.value)}
                placeholder="openrouter / anthropic / openai"
                disabled={!isOwner || saving}
              />
            </label>

            <label
              className="block space-y-1.5 text-xs font-medium"
              style={{ color: "var(--ink-secondary)" }}
            >
              <span>Max calls per pass</span>
              <input
                type="number"
                min={1}
                max={100}
                className="sanctuary-input font-mono text-xs tabular-nums"
                value={maxCalls}
                onChange={(e) => setMaxCalls(e.target.value)}
                disabled={!isOwner || saving}
              />
            </label>

            <label
              className="block space-y-1.5 text-xs font-medium sm:col-span-2"
              style={{ color: "var(--ink-secondary)" }}
            >
              <span>Endpoint URL</span>
              <input
                className="sanctuary-input font-mono text-xs"
                value={endpoint}
                onChange={(e) => setEndpoint(e.target.value)}
                placeholder="https://openrouter.ai/api/v1"
                disabled={!isOwner || saving}
              />
            </label>

            <label
              className="block space-y-1.5 text-xs font-medium sm:col-span-2"
              style={{ color: "var(--ink-secondary)" }}
            >
              <span>Model ID</span>
              <input
                className="sanctuary-input font-mono text-xs"
                value={model}
                onChange={(e) => setModel(e.target.value)}
                placeholder="Required for Hybrid and API modes"
                disabled={!isOwner || saving}
              />
            </label>

            <label
              className="block space-y-1.5 text-xs font-medium sm:col-span-2"
              style={{ color: "var(--ink-secondary)" }}
            >
              <span>API key</span>
              <input
                type="password"
                autoComplete="new-password"
                className="sanctuary-input font-mono text-xs"
                value={apiKey}
                onChange={(e) => {
                  setApiKey(e.target.value);
                  if (e.target.value) setClearApiKey(false);
                }}
                placeholder={
                  config?.api_key_configured ? "Replace saved API key" : "API key (optional for local models)"
                }
                disabled={!isOwner || saving}
              />
            </label>

            {isOwner && config?.api_key_configured && (
              <label
                className="flex cursor-pointer items-center gap-2 text-xs sm:col-span-2"
                style={{ color: "var(--ink-secondary)" }}
              >
                <input
                  type="checkbox"
                  className="h-4 w-4 accent-[var(--lime)]"
                  checked={clearApiKey}
                  onChange={(e) => {
                    setClearApiKey(e.target.checked);
                    if (e.target.checked) setApiKey("");
                  }}
                  disabled={Boolean(apiKey.trim()) || saving}
                />
                Remove saved API key
              </label>
            )}
          </div>

          <p className="text-xs" style={{ color: "var(--ink-muted)" }}>
            Changing the provider or endpoint clears the saved API key and growth-context sharing. Save again
            to configure credentials or opt in at the new destination.
          </p>

          {/* Growth context opt-in */}
          <label
            className="flex cursor-pointer items-start justify-between gap-4 rounded-lg border p-4"
            style={{ borderColor: "var(--border-subtle)", background: "var(--surface-2)" }}
          >
            <span className="space-y-0.5">
              <span className="block text-sm font-medium" style={{ color: "var(--ink-primary)" }}>
                Share growth context with classifier
              </span>
              <span className="block text-xs" style={{ color: "var(--ink-muted)" }}>
                Opt in to include anonymized Soul Tree branch context when classifying ambiguous tasks.
              </span>
            </span>
            <input
              type="checkbox"
              className="mt-1 h-4 w-4 accent-[var(--lime)]"
              checked={shareGrowthContext}
              onChange={(e) => setShareGrowthContext(e.target.checked)}
              disabled={!isOwner || saving}
            />
          </label>

          {/* Footer note & save */}
          <div
            className="flex flex-wrap items-center justify-between gap-3 border-t pt-4"
            style={{ borderColor: "var(--border-subtle)" }}
          >
            <p className="text-xs" style={{ color: "var(--ink-muted)" }}>
              Saved API keys are write-only: they are sent once and never returned to clients.
            </p>
            {isOwner && (
              <button type="submit" className="sanctuary-btn-primary text-xs" disabled={saving}>
                <Save className="h-3.5 w-3.5" aria-hidden="true" />
                {saving ? "Saving…" : "Save settings"}
              </button>
            )}
          </div>
        </form>
      )}
    </section>
  );
}
