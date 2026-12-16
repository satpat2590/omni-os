import { KeyRound, Lock, Server, Sparkles } from "lucide-react";
import { type FormEvent, useEffect, useRef, useState } from "react";
import { authStatus, type Connection, login, normalizeBridge, Offline, pair } from "../api/client";

type AuthMode = "login" | "pair";

function deviceLabel(): string {
  if (typeof navigator === "undefined") return "Web browser";
  const ua = navigator.userAgent;
  if (/iPhone|iPad|iPod/i.test(ua)) return "iOS browser";
  if (/Android/i.test(ua)) return "Android browser";
  if (/Macintosh|Mac OS X/i.test(ua)) return "Mac browser";
  if (/Windows/i.test(ua)) return "Windows browser";
  if (/Linux/i.test(ua)) return "Linux browser";
  return "Web browser";
}

function hostSummary(bridge: string): string {
  try {
    return new URL(normalizeBridge(bridge)).host;
  } catch {
    return bridge.trim() || "your bridge";
  }
}

function BotanicalEmblem() {
  return (
    <div
      className="relative mx-auto flex h-16 w-16 items-center justify-center rounded-2xl"
      style={{
        background:
          "radial-gradient(circle at 35% 28%, rgba(52, 211, 153, 0.28), rgba(56, 189, 248, 0.14) 55%, rgba(14, 23, 21, 0.9) 100%)",
        border: "1px solid var(--border-hover)",
        boxShadow: "0 0 42px -8px rgba(52, 211, 153, 0.45)",
      }}
      aria-hidden="true"
    >
      <svg viewBox="0 0 48 48" className="h-9 w-9" fill="none" aria-hidden="true">
        <title>Atma Sanctuary emblem</title>
        <path
          d="M24 41V22M24 26C19 23 15 18 14 12C19.5 13 23 16.5 24 22ZM24 22C29 19 33 14.5 34.5 9C29 10 25.5 14 24 19.5"
          stroke="url(#atma-emblem-stroke)"
          strokeWidth="2.2"
          strokeLinecap="round"
          strokeLinejoin="round"
        />
        <circle cx="24" cy="11" r="2.8" fill="#a7f3d0" />
        <circle cx="14.5" cy="12.5" r="2" fill="#34d399" opacity="0.85" />
        <circle cx="34" cy="9.5" r="2" fill="#38bdf8" opacity="0.9" />
        <defs>
          <linearGradient
            id="atma-emblem-stroke"
            x1="14"
            y1="9"
            x2="34"
            y2="41"
            gradientUnits="userSpaceOnUse"
          >
            <stop stopColor="#a7f3d0" />
            <stop offset="0.55" stopColor="#34d399" />
            <stop offset="1" stopColor="#38bdf8" />
          </linearGradient>
        </defs>
      </svg>
    </div>
  );
}

export function Pair({ suggested, onPaired }: { suggested: string; onPaired: (conn: Connection) => void }) {
  const [bridge, setBridge] = useState(suggested);
  const [mode, setMode] = useState<AuthMode>("pair");
  const userTouchedRef = useRef(false);
  const [authProbed, setAuthProbed] = useState(!suggested.trim());
  const [passwordEnabled, setPasswordEnabled] = useState(false);
  const [pairingEnabled, setPairingEnabled] = useState(true);
  const [showServerInput, setShowServerInput] = useState(!suggested);

  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const trimmed = bridge.trim();
    if (!trimmed) {
      setPasswordEnabled(false);
      setAuthProbed(true);
      return;
    }
    try {
      normalizeBridge(trimmed);
    } catch {
      setAuthProbed(true);
      return;
    }

    let cancelled = false;
    const isInitialSuggested = trimmed === suggested.trim();
    const timer = window.setTimeout(
      async () => {
        try {
          const status = await authStatus(trimmed);
          if (cancelled) return;
          const pw = Boolean(status.password_login_enabled);
          const pairing = status.pairing_enabled !== false;
          setPasswordEnabled(pw);
          setPairingEnabled(pairing);
          if (isInitialSuggested && !userTouchedRef.current) {
            setMode(pw ? "login" : "pair");
          }
        } catch {
          if (!cancelled) {
            setPasswordEnabled(false);
            setPairingEnabled(true);
          }
        } finally {
          if (!cancelled) setAuthProbed(true);
        }
      },
      isInitialSuggested ? 0 : 350,
    );

    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [bridge, suggested]);

  async function submitLogin(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      onPaired(await login(bridge, username, password, deviceLabel()));
    } catch (failure) {
      setError(
        failure instanceof Offline
          ? "Can't reach the bridge. Check the server address and try again."
          : (failure as Error).message,
      );
    } finally {
      setBusy(false);
    }
  }

  async function submitPair(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      onPaired(await pair(bridge, code));
    } catch (failure) {
      setError(
        failure instanceof Offline
          ? "Can't reach the bridge. Check the address. If the bridge uses its own certificate, install its CA on this device first (the owner's invite prints where)."
          : (failure as Error).message,
      );
    } finally {
      setBusy(false);
    }
  }

  function switchMode(next: AuthMode) {
    userTouchedRef.current = true;
    setError(null);
    setMode(next);
  }

  return (
    <main
      data-auth-ready={authProbed ? "true" : "false"}
      className="relative flex min-h-screen items-center justify-center overflow-hidden px-4 py-12"
    >
      {/* Ambient botanical sanctuary glow */}
      <div
        className="pointer-events-none fixed inset-0 -z-10"
        style={{
          background:
            "radial-gradient(ellipse 65% 50% at 50% 25%, rgba(52, 211, 153, 0.10) 0%, transparent 65%), radial-gradient(ellipse 55% 45% at 75% 85%, rgba(56, 189, 248, 0.08) 0%, transparent 65%)",
        }}
        aria-hidden="true"
      />

      <div className="w-full max-w-md space-y-6">
        <div className="space-y-3 text-center">
          <BotanicalEmblem />
          <div className="space-y-1.5">
            <p className="sanctuary-section-label inline-flex items-center gap-1.5">
              <Sparkles className="h-3 w-3" style={{ color: "var(--accent-emerald)" }} />
              Atma Sanctuary
            </p>
            <h1
              className="font-display text-3xl font-semibold tracking-tight"
              style={{ color: "var(--ink-primary)" }}
            >
              {mode === "login" ? "Sign in to Atma" : "Connect to your Atma"}
            </h1>
            <p className="mx-auto max-w-sm text-sm leading-relaxed" style={{ color: "var(--ink-secondary)" }}>
              {mode === "login"
                ? "Enter your credentials to enter your living Soul Tree and daily Dharma."
                : "Redeem a one-time pairing code generated by your Atma bridge. Credentials stay private in this browser."}
            </p>
          </div>
        </div>

        <div className="sanctuary-glass rounded-2xl p-6 sm:p-7">
          {mode === "login" ? (
            <form onSubmit={submitLogin} className="space-y-4">
              {suggested && !showServerInput ? (
                <div
                  className="flex items-center justify-between gap-2 rounded-xl px-3.5 py-2.5 text-xs"
                  style={{
                    background: "var(--surface-2)",
                    border: "1px solid var(--border-subtle)",
                    color: "var(--ink-secondary)",
                  }}
                >
                  <span className="inline-flex min-w-0 items-center gap-2 truncate">
                    <Server className="h-3.5 w-3.5 shrink-0" style={{ color: "var(--accent-emerald)" }} />
                    <span className="truncate font-mono">{hostSummary(bridge)}</span>
                  </span>
                  <button
                    type="button"
                    className="shrink-0 font-medium underline-offset-4 hover:underline"
                    style={{ color: "var(--ink-primary)" }}
                    onClick={() => setShowServerInput(true)}
                  >
                    Change server
                  </button>
                </div>
              ) : (
                <label
                  className="block space-y-1.5 text-sm font-medium"
                  style={{ color: "var(--ink-secondary)" }}
                >
                  <span>Bridge address</span>
                  <input
                    className="sanctuary-input font-mono text-sm"
                    name="bridge"
                    value={bridge}
                    onChange={(e) => setBridge(e.target.value)}
                    placeholder="https://my-computer.local:8766"
                    autoComplete="url"
                    inputMode="url"
                    required
                  />
                </label>
              )}

              <label
                className="block space-y-1.5 text-sm font-medium"
                style={{ color: "var(--ink-secondary)" }}
              >
                <span>Username or email</span>
                <input
                  className="sanctuary-input"
                  name="username"
                  value={username}
                  onChange={(e) => setUsername(e.target.value)}
                  placeholder="your-username"
                  autoComplete="username"
                  autoCapitalize="none"
                  spellCheck={false}
                  required
                />
              </label>

              <label
                className="block space-y-1.5 text-sm font-medium"
                style={{ color: "var(--ink-secondary)" }}
              >
                <span>Password</span>
                <input
                  className="sanctuary-input"
                  type="password"
                  name="password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder="••••••••••••"
                  autoComplete="current-password"
                  required
                />
              </label>

              {error && (
                <p
                  role="alert"
                  className="rounded-xl px-3.5 py-2.5 text-sm"
                  style={{
                    background: "var(--accent-rose-soft)",
                    border: "1px solid color-mix(in srgb, var(--accent-rose) 38%, transparent)",
                    color: "var(--accent-rose)",
                  }}
                >
                  {error}
                </p>
              )}

              <button type="submit" disabled={busy} className="sanctuary-btn-primary w-full py-2.5">
                <Lock className="h-4 w-4" />
                {busy ? "Signing in…" : "Sign in"}
              </button>

              {pairingEnabled && (
                <div className="pt-2 text-center">
                  <button
                    type="button"
                    className="text-xs font-medium transition-colors hover:underline"
                    style={{ color: "var(--ink-secondary)" }}
                    onClick={() => switchMode("pair")}
                  >
                    Pair with a one-time code
                  </button>
                </div>
              )}
            </form>
          ) : (
            <form onSubmit={submitPair} className="space-y-4">
              <label
                className="block space-y-1.5 text-sm font-medium"
                style={{ color: "var(--ink-secondary)" }}
              >
                <span>Bridge address</span>
                <input
                  className="sanctuary-input font-mono text-sm"
                  name="bridge"
                  value={bridge}
                  onChange={(e) => setBridge(e.target.value)}
                  placeholder="https://my-computer.local:8766"
                  autoComplete="url"
                  inputMode="url"
                  required
                />
              </label>

              <label
                className="block space-y-1.5 text-sm font-medium"
                style={{ color: "var(--ink-secondary)" }}
              >
                <span>Pairing code</span>
                <input
                  className="sanctuary-input font-mono tracking-wider"
                  name="code"
                  value={code}
                  onChange={(e) => {
                    userTouchedRef.current = true;
                    setCode(e.target.value.toUpperCase());
                  }}
                  placeholder="XXXXX-XXXXX"
                  autoComplete="one-time-code"
                  autoCapitalize="characters"
                  spellCheck={false}
                  required
                />
              </label>

              {error && (
                <p
                  role="alert"
                  className="rounded-xl px-3.5 py-2.5 text-sm"
                  style={{
                    background: "var(--accent-rose-soft)",
                    border: "1px solid color-mix(in srgb, var(--accent-rose) 38%, transparent)",
                    color: "var(--accent-rose)",
                  }}
                >
                  {error}
                </p>
              )}

              <button type="submit" disabled={busy} className="sanctuary-btn-primary w-full py-2.5">
                <KeyRound className="h-4 w-4" />
                {busy ? "Pairing…" : "Pair this device"}
              </button>

              {(passwordEnabled || !bridge.trim()) && (
                <div className="pt-2 text-center">
                  <button
                    type="button"
                    className="text-xs font-medium transition-colors hover:underline"
                    style={{ color: "var(--ink-secondary)" }}
                    onClick={() => switchMode("login")}
                  >
                    Sign in with password instead
                  </button>
                </div>
              )}
            </form>
          )}
        </div>

        <p className="text-center text-xs leading-relaxed" style={{ color: "var(--ink-muted)" }}>
          {mode === "pair" ? (
            <>
              Run <code>atma_agent.py invite</code> on your Atma host to generate a one-time code.
            </>
          ) : (
            "Your session token is stored only in this browser's IndexedDB and can be revoked anytime."
          )}
        </p>
      </div>
    </main>
  );
}

export const SignIn = Pair;
