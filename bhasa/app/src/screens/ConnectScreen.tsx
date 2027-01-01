import { CheckCircle2, Link2, LogOut } from "lucide-react";
import { type FormEvent, useState } from "react";
import { bhasaApi } from "../lib/api";
import { validateDesktopBridgeOrigin } from "../lib/desktop";
import { hashForRoute } from "../lib/router";
import { disconnectSession, type SessionState, saveStandaloneConnection } from "../lib/session";

interface ConnectScreenProps {
  session: SessionState;
  onConnected: () => Promise<void>;
  onNavigatePacks: () => void;
}

export function ConnectScreen({ session, onConnected, onNavigatePacks }: ConnectScreenProps) {
  const defaultBridge =
    session.connection?.bridge ||
    session.launcherHostUrl ||
    (typeof window !== "undefined" && !session.desktop ? window.location.origin : "");
  const [bridge, setBridge] = useState(defaultBridge);
  const [mode, setMode] = useState<"password" | "pair">("password");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setSubmitting(true);
    setError(null);
    try {
      const validatedBridge = await validateDesktopBridgeOrigin(bridge);
      const conn =
        mode === "password"
          ? await bhasaApi.login(validatedBridge, username, password)
          : await bhasaApi.pair(validatedBridge, code);
      await saveStandaloneConnection(conn);
      await onConnected();
      onNavigatePacks();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Connection failed.");
    } finally {
      setSubmitting(false);
    }
  }

  async function handleDisconnect() {
    await disconnectSession();
    await onConnected();
  }

  return (
    <section aria-labelledby="connect-title" className="space-y-5">
      <div>
        <p className="bhasa-cap">Host Connection</p>
        <h1 id="connect-title" className="mt-1 text-2xl font-semibold tracking-tight">
          Omni Host
        </h1>
      </div>

      {session.connection && (
        <div className="bhasa-card flex flex-wrap items-center justify-between gap-4 p-5">
          <div className="space-y-1">
            <div className="flex items-center gap-2 text-sm font-semibold">
              <CheckCircle2 className="h-4 w-4" style={{ color: "var(--lime)" }} aria-hidden="true" />
              <span>Connected to {session.connection.bridge}</span>
            </div>
            <div className="font-mono text-xs" style={{ color: "var(--ink-muted)" }}>
              {session.connection.name} ·{" "}
              {session.connection.source === "omni-host" ? "Omni browser session" : "Standalone credential"}
            </div>
          </div>
          {session.connection.source === "bhasa" ? (
            <button type="button" className="bhasa-btn-ghost text-xs" onClick={() => void handleDisconnect()}>
              <LogOut className="h-3.5 w-3.5" aria-hidden="true" />
              Disconnect
            </button>
          ) : (
            <a href={hashForRoute({ name: "packs" })} className="bhasa-btn-primary text-xs">
              View Languages
            </a>
          )}
        </div>
      )}

      <form onSubmit={(e) => void handleSubmit(e)} className="bhasa-card space-y-4 p-6">
        <div className="flex items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <Link2 className="h-4 w-4" style={{ color: "var(--lime)" }} aria-hidden="true" />
            <h2 className="font-semibold">
              {session.connection ? "Switch or pair another host" : "Sign in or pair"}
            </h2>
          </div>
          <div className="flex gap-1.5">
            <button
              type="button"
              className={mode === "password" ? "bhasa-btn-primary text-xs" : "bhasa-btn-ghost text-xs"}
              onClick={() => setMode("password")}
            >
              Password
            </button>
            <button
              type="button"
              className={mode === "pair" ? "bhasa-btn-primary text-xs" : "bhasa-btn-ghost text-xs"}
              onClick={() => setMode("pair")}
            >
              Pairing code
            </button>
          </div>
        </div>

        <label className="block space-y-1.5 text-sm">
          <span style={{ color: "var(--ink-muted)" }}>Omni host URL</span>
          <input
            type="url"
            required
            className="bhasa-input"
            value={bridge}
            onChange={(e) => setBridge(e.target.value)}
            placeholder="https://127.0.0.1:8765"
          />
        </label>

        {mode === "password" ? (
          <div className="grid gap-3 sm:grid-cols-2">
            <label className="block space-y-1.5 text-sm">
              <span style={{ color: "var(--ink-muted)" }}>Username</span>
              <input
                type="text"
                required
                autoComplete="username"
                className="bhasa-input"
                value={username}
                onChange={(e) => setUsername(e.target.value)}
              />
            </label>
            <label className="block space-y-1.5 text-sm">
              <span style={{ color: "var(--ink-muted)" }}>Password</span>
              <input
                type="password"
                required
                autoComplete="current-password"
                className="bhasa-input"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
              />
            </label>
          </div>
        ) : (
          <label className="block space-y-1.5 text-sm">
            <span style={{ color: "var(--ink-muted)" }}>Pairing code</span>
            <input
              type="text"
              required
              className="bhasa-input font-mono"
              value={code}
              onChange={(e) => setCode(e.target.value)}
              placeholder="XXXXX-XXXXX"
            />
          </label>
        )}

        {error && (
          <p role="alert" className="text-sm" style={{ color: "var(--accent-rose)" }}>
            {error}
          </p>
        )}

        <button type="submit" className="bhasa-btn-primary text-sm" disabled={submitting}>
          {submitting ? "Connecting..." : mode === "password" ? "Sign in" : "Pair device"}
        </button>
      </form>
    </section>
  );
}
