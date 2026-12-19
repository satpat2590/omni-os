// Omni Desktop ships its own copy of the UI, so it has to update itself to stay in step with its
// host. This checks the release endpoint when the app opens and every few hours, and offers a
// restart once a newer signed build is out. The web app never shows it: it is the host's own build.
import { Download, X } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { platform } from "../platform";

export const UPDATE_CHECK_INTERVAL_MS = 6 * 60 * 60 * 1000;

export interface DesktopUpdate {
  version: string | null;
  current: string | null;
  installing: boolean;
  error: string | null;
  visible: boolean;
  install: () => Promise<void>;
  dismiss: () => void;
}

export function useDesktopUpdate(intervalMs = UPDATE_CHECK_INTERVAL_MS): DesktopUpdate {
  const [version, setVersion] = useState<string | null>(null);
  const [current, setCurrent] = useState<string | null>(null);
  const [dismissed, setDismissed] = useState<string | null>(null);
  const [installing, setInstalling] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (platform.runtime !== "desktop") return;
    let cancelled = false;
    const check = () =>
      platform
        .checkForUpdate()
        .then((status) => {
          if (cancelled || !status.configured) return;
          setCurrent(status.current_version);
          setVersion(status.available?.version ?? null);
        })
        .catch(() => {
          // Offline or the release host is down: try again at the next check.
        });
    void check();
    const timer = window.setInterval(check, intervalMs);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [intervalMs]);

  const install = useCallback(async () => {
    setInstalling(true);
    setError(null);
    try {
      await platform.installUpdate(); // restarts the app when it succeeds
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : String(failure));
    } finally {
      setInstalling(false);
    }
  }, []);

  const dismiss = useCallback(() => setDismissed(version), [version]);

  return {
    version,
    current,
    installing,
    error,
    visible: Boolean(version) && dismissed !== version,
    install,
    dismiss,
  };
}

export function UpdateBanner({ update }: { update: DesktopUpdate }) {
  if (!update.visible) return null;
  return (
    <div
      className="sanctuary-glass pointer-events-auto flex flex-wrap items-center justify-between gap-3 rounded-lg px-4 py-2.5 text-sm"
      role="status"
      style={{
        borderColor: "color-mix(in srgb, var(--lime) 40%, var(--border-subtle))",
        color: "var(--ink-primary)",
      }}
    >
      <span className="flex items-center gap-2">
        <Download className="h-4 w-4 shrink-0" style={{ color: "var(--lime)" }} aria-hidden="true" />
        <span>
          {update.error
            ? `The update didn't install: ${update.error}`
            : `Omni v${update.version} is ready${update.current ? ` (you have v${update.current})` : ""}.`}
        </span>
      </span>
      <span className="flex items-center gap-2">
        <button
          type="button"
          className="sanctuary-btn-primary px-3 py-1 text-xs"
          disabled={update.installing}
          onClick={() => void update.install()}
        >
          {update.installing ? "Installing…" : update.error ? "Try again" : "Restart to update"}
        </button>
        <button
          type="button"
          className="shrink-0 rounded p-1 transition-colors hover:opacity-80"
          style={{ color: "var(--ink-muted)" }}
          aria-label="Later"
          disabled={update.installing}
          onClick={update.dismiss}
        >
          <X className="h-4 w-4" />
        </button>
      </span>
    </div>
  );
}
