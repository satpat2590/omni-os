import { KeyRound, Lock, Server, Shield } from "lucide-react";
import { type FormEvent, useEffect, useRef, useState } from "react";
import {
  authStatus,
  type Connection,
  login,
  normalizeBridge,
  Offline,
  openPasskeySession,
  pair,
} from "../api/client";
import { platform } from "../platform";

type AuthMode = "login" | "pair" | "passkey";

function deviceLabel(): string {
  if (platform.runtime === "desktop") return "Omni Desktop";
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
    return bridge.trim() || "your host";
  }
}

/** True for an https bridge on another machine: one that may use its own certificate. */
function isRemoteHttps(bridge: string): boolean {
  try {
    const url = new URL(normalizeBridge(bridge));
    return url.protocol === "https:" && !["localhost", "127.0.0.1", "[::1]"].includes(url.hostname);
  } catch {
    return false;
  }
}

/** What to say when the bridge can't be reached, with the one thing most likely to fix it here. */
export function offlineMessage(bridge: string, desktop: boolean, pinned: boolean): string {
  const host = hostSummary(bridge);
  if (!desktop) {
    return `Can't reach ${host}. Check the address. If the bridge uses its own certificate, install its CA on this device first.`;
  }
  if (pinned) {
    return `Can't reach ${host}, or its certificate doesn't match the pinned CA fingerprint. Check the address and the fingerprint.`;
  }
  if (isRemoteHttps(bridge)) {
    return `Can't reach ${host}. Check the address. If the bridge uses its own certificate, paste its CA fingerprint below (atma_agent.py invite shows it).`;
  }
  return `Can't reach ${host}. Check that the bridge is running and the address is right.`;
}

function OmniEmblem() {
  return (
    <div
      className="relative mx-auto flex h-14 w-14 items-center justify-center rounded-xl border"
      style={{
        background: "var(--surface-active)",
        borderColor: "color-mix(in srgb, var(--lime) 42%, var(--border-subtle))",
        color: "var(--lime)",
      }}
      aria-hidden="true"
    >
      <svg viewBox="0 0 36 36" className="h-7 w-7" fill="none" aria-hidden="true">
        <title>Omni Studio emblem</title>
        <circle cx="18" cy="18" r="11" stroke="currentColor" strokeWidth="2.4" />
        <circle cx="18" cy="18" r="4.2" fill="currentColor" />
        <path
          d="M18 3V7M18 29V33M3 18H7M29 18H33"
          stroke="currentColor"
          strokeWidth="2"
          strokeLinecap="round"
        />
      </svg>
    </div>
  );
}

export function Pair({
  suggested,
  onPaired,
  onCancel,
  passkeyRequired = false,
  onForget,
}: {
  suggested: string;
  onPaired: (conn: Connection) => void | Promise<void>;
  onCancel?: () => void;
  passkeyRequired?: boolean;
  onForget?: () => void;
}) {
  const isDesktop = platform.runtime === "desktop";
  const supportsPinnedCa = platform.capabilities.pinnedLanCa;
  const supportsMultiHost = platform.capabilities.multiHost;

  const [bridge, setBridge] = useState(suggested);
  const [mode, setMode] = useState<AuthMode>("pair");
  const userTouchedRef = useRef(false);
  const [authProbed, setAuthProbed] = useState(!suggested.trim());
  const [passwordEnabled, setPasswordEnabled] = useState(false);
  const [pairingEnabled, setPairingEnabled] = useState(true);
  const [passkeysOn, setPasskeysOn] = useState(passkeyRequired);
  const [showServerInput, setShowServerInput] = useState(!suggested);

  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [profileLabel, setProfileLabel] = useState("");
  const [caFingerprint, setCaFingerprint] = useState("");
  const [showDesktopAdvanced, setShowDesktopAdvanced] = useState(false);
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
          const status = await authStatus(trimmed, caFingerprint.trim() || undefined);
          if (cancelled) return;
          const pw = Boolean(status.password_login_enabled);
          const pairing = status.pairing_enabled !== false;
          const keys = Boolean(status.passkeys_enabled) && platform.runtime === "web";
          setPasswordEnabled(pw);
          setPairingEnabled(pairing);
          setPasskeysOn(keys || passkeyRequired);
          if (isInitialSuggested && !userTouchedRef.current) {
            setMode(passkeyRequired || keys ? "passkey" : pw ? "login" : "pair");
          }
        } catch {
          if (!cancelled) {
            setPasswordEnabled(false);
            setPairingEnabled(true);
            setPasskeysOn(passkeyRequired);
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
  }, [bridge, caFingerprint, suggested, passkeyRequired]);

  const connectOptions =
    profileLabel.trim() || caFingerprint.trim()
      ? {
          ...(profileLabel.trim() ? { label: profileLabel.trim() } : {}),
          ...(caFingerprint.trim() ? { caFingerprint: caFingerprint.trim() } : {}),
        }
      : undefined;

  function showFailure(failure: unknown) {
    if (!(failure instanceof Offline)) return setError((failure as Error).message);
    const pinned = Boolean(caFingerprint.trim());
    setError(offlineMessage(bridge, isDesktop, pinned));
    // The fix is usually the CA pin, so open the field that takes it.
    if (supportsPinnedCa && !pinned && isRemoteHttps(bridge)) setShowDesktopAdvanced(true);
  }

  async function submitLogin(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      onPaired(await login(bridge, username, password, deviceLabel(), connectOptions));
    } catch (failure) {
      showFailure(failure);
    } finally {
      setBusy(false);
    }
  }

  async function submitPair(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      onPaired(await pair(bridge, code, connectOptions));
    } catch (failure) {
      showFailure(failure);
    } finally {
      setBusy(false);
    }
  }

  async function submitPasskey(kind: "register" | "sign-in") {
    setBusy(true);
    setError(null);
    try {
      await onPaired(await openPasskeySession(kind === "register" ? code.trim() : undefined));
    } catch (failure) {
      showFailure(failure);
    } finally {
      setBusy(false);
    }
  }

  function switchMode(next: AuthMode) {
    userTouchedRef.current = true;
    setError(null);
    setMode(next);
  }

  const desktopFields = (supportsMultiHost || supportsPinnedCa) && (
    <div className="border-t pt-3" style={{ borderColor: "var(--border-subtle)" }}>
      <button
        type="button"
        className="inline-flex items-center gap-1.5 text-xs font-medium transition-colors hover:opacity-85"
        style={{ color: "var(--ink-secondary)" }}
        onClick={() => setShowDesktopAdvanced((v) => !v)}
      >
        <Shield className="h-3.5 w-3.5" style={{ color: "var(--lime)" }} aria-hidden="true" />
        {showDesktopAdvanced ? "Hide desktop host options" : "Desktop profile label & LAN CA pin"}
      </button>

      {showDesktopAdvanced && (
        <div className="mt-3 space-y-3">
          {supportsMultiHost && (
            <label className="block space-y-1 text-xs font-medium" style={{ color: "var(--ink-secondary)" }}>
              <span>Profile label (optional)</span>
              <input
                className="sanctuary-input text-xs"
                name="profileLabel"
                value={profileLabel}
                onChange={(e) => setProfileLabel(e.target.value)}
                placeholder="Home Studio Host"
              />
            </label>
          )}
          {supportsPinnedCa && (
            <label className="block space-y-1 text-xs font-medium" style={{ color: "var(--ink-secondary)" }}>
              <span>Pinned LAN CA fingerprint (optional)</span>
              <input
                className="sanctuary-input font-mono text-xs"
                name="caFingerprint"
                value={caFingerprint}
                onChange={(e) => setCaFingerprint(e.target.value)}
                placeholder="SHA256:AA:BB:CC:..."
                spellCheck={false}
              />
            </label>
          )}
        </div>
      )}
    </div>
  );

  return (
    <main
      data-auth-ready={authProbed ? "true" : "false"}
      className="relative flex min-h-screen items-center justify-center overflow-hidden px-4 py-12"
      style={{ background: "var(--bg-canvas)" }}
    >
      <div
        className="pointer-events-none fixed inset-0 -z-10"
        style={{
          background:
            "radial-gradient(ellipse 60% 45% at 50% 18%, rgba(200, 250, 132, 0.06) 0%, transparent 65%), radial-gradient(ellipse 55% 45% at 75% 85%, rgba(28, 60, 57, 0.22) 0%, transparent 65%)",
        }}
        aria-hidden="true"
      />

      <div className="w-full max-w-md space-y-6">
        <div className="space-y-3 text-center">
          <OmniEmblem />
          <div className="space-y-1.5">
            <p className="studio-cap inline-flex items-center gap-2">
              Omni Studio {isDesktop ? "· Desktop" : "· Web"}
            </p>
            <h1
              className="font-display text-3xl font-semibold tracking-tight"
              style={{ color: "var(--ink-primary)" }}
            >
              {mode === "login" || mode === "passkey" ? "Sign in to Atma" : "Connect to your Atma"}
            </h1>
            <p className="mx-auto max-w-sm text-sm leading-relaxed" style={{ color: "var(--ink-secondary)" }}>
              {mode === "login"
                ? "Connect to your Omni Host for your Soul Tree, daily Dharma, domains, and host controls."
                : mode === "passkey"
                  ? "Use a device-bound passkey enrolled for this Atma, or a one-time invite from the owner."
                  : "Redeem a one-time pairing code generated by your Omni Host."}
            </p>
          </div>
        </div>

        <div className="sanctuary-card p-6 sm:p-7">
          {mode === "passkey" ? (
            <div className="space-y-4">
              <button
                type="button"
                disabled={busy}
                className="sanctuary-btn-primary w-full py-2.5"
                onClick={() => void submitPasskey("sign-in")}
              >
                <Lock className="h-4 w-4" />
                {busy ? "Waiting for passkey…" : "Sign in with a passkey"}
              </button>
              {!passkeyRequired && (
                <form
                  onSubmit={(event) => {
                    event.preventDefault();
                    void submitPasskey("register");
                  }}
                  className="space-y-4"
                >
                  <label
                    className="block space-y-1.5 text-xs font-medium"
                    style={{ color: "var(--ink-secondary)" }}
                  >
                    <span>Passkey invite</span>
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
                      className="rounded-lg px-3.5 py-2.5 text-sm"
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
                    {busy ? "Enrolling…" : "Enroll a passkey"}
                  </button>
                </form>
              )}
              {passkeyRequired && error && (
                <p
                  role="alert"
                  className="rounded-lg px-3.5 py-2.5 text-sm"
                  style={{
                    background: "var(--accent-rose-soft)",
                    border: "1px solid color-mix(in srgb, var(--accent-rose) 38%, transparent)",
                    color: "var(--accent-rose)",
                  }}
                >
                  {error}
                </p>
              )}
              {!passkeyRequired && pairingEnabled && (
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
              {!passkeyRequired && passwordEnabled && (
                <div className="text-center">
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
              {onForget && (
                <button
                  type="button"
                  className="sanctuary-btn-ghost w-full text-xs"
                  disabled={busy}
                  onClick={onForget}
                >
                  Forget saved data and unsent check-ins
                </button>
              )}
            </div>
          ) : mode === "login" ? (
            <form onSubmit={submitLogin} className="space-y-4">
              {suggested && !showServerInput ? (
                <div
                  className="flex items-center justify-between gap-2 rounded-lg px-3.5 py-2.5 text-xs"
                  style={{
                    background: "var(--surface-2)",
                    border: "1px solid var(--border-subtle)",
                    color: "var(--ink-secondary)",
                  }}
                >
                  <span className="inline-flex min-w-0 items-center gap-2 truncate">
                    <Server className="h-3.5 w-3.5 shrink-0" style={{ color: "var(--lime)" }} />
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
                  className="block space-y-1.5 text-xs font-medium"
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
                className="block space-y-1.5 text-xs font-medium"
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
                className="block space-y-1.5 text-xs font-medium"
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

              {desktopFields}

              {error && (
                <p
                  role="alert"
                  className="rounded-lg px-3.5 py-2.5 text-sm"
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
              {passkeysOn && (
                <div className="text-center">
                  <button
                    type="button"
                    className="text-xs font-medium transition-colors hover:underline"
                    style={{ color: "var(--ink-secondary)" }}
                    onClick={() => switchMode("passkey")}
                  >
                    Use a passkey
                  </button>
                </div>
              )}
            </form>
          ) : (
            <form onSubmit={submitPair} className="space-y-4">
              <label
                className="block space-y-1.5 text-xs font-medium"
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
                className="block space-y-1.5 text-xs font-medium"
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

              {desktopFields}

              {error && (
                <p
                  role="alert"
                  className="rounded-lg px-3.5 py-2.5 text-sm"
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
              {passkeysOn && (
                <div className="text-center">
                  <button
                    type="button"
                    className="text-xs font-medium transition-colors hover:underline"
                    style={{ color: "var(--ink-secondary)" }}
                    onClick={() => switchMode("passkey")}
                  >
                    Use a passkey
                  </button>
                </div>
              )}
            </form>
          )}

          {onCancel && (
            <div className="mt-4 border-t pt-3 text-center" style={{ borderColor: "var(--border-subtle)" }}>
              <button type="button" className="sanctuary-btn-ghost text-xs" onClick={onCancel}>
                Back to active host
              </button>
            </div>
          )}
        </div>

        <p className="text-center text-xs leading-relaxed" style={{ color: "var(--ink-muted)" }}>
          {mode === "passkey" ? (
            <>
              Run <code>atma_agent.py invite --passkey</code> on your Omni Host. The session stays in a
              Secure, HttpOnly cookie.
            </>
          ) : mode === "pair" ? (
            <>
              Run <code>atma_agent.py invite</code> on your Omni Host to generate a one-time code.
            </>
          ) : isDesktop ? (
            "Your session token is stored strictly in your system credential store and never written to disk in plaintext."
          ) : (
            "Your session token is stored only in this browser's IndexedDB and can be revoked anytime."
          )}
        </p>
      </div>
    </main>
  );
}

export const SignIn = Pair;
