import { ArrowLeft, ChevronDown, Languages, Settings } from "lucide-react";
import { createContext, type ReactNode, useContext, useState } from "react";
import { createPortal } from "react-dom";
import { callAuthed } from "../lib/api";
import { syncLocalSessionsToOmni } from "../lib/localEngine";
import { describeLanguage } from "../lib/roadmap";
import { hashForRoute, type Route } from "../lib/router";
import type { SessionPhase, SessionState } from "../lib/session";
import type { HostConnection } from "../lib/storage";

interface NavShellProps {
  packs: SessionState["packs"];
  route: Route;
  phase: SessionPhase;
  mounted: boolean;
  hostLabel: string | null;
  connection: HostConnection | null;
  pendingLocalSessions: number;
  refreshing: boolean;
  onRefresh: () => void;
  onSynced?: () => void;
  children: ReactNode;
}

const ToolSlot = createContext<HTMLDivElement | null>(null);

export function LearningTools({ children }: { children: ReactNode }) {
  const target = useContext(ToolSlot);
  return target ? createPortal(children, target) : null;
}

export function NavShell({
  packs,
  route,
  phase,
  mounted,
  hostLabel,
  connection,
  pendingLocalSessions,
  refreshing,
  onRefresh,
  onSynced,
  children,
}: NavShellProps) {
  const [slot, setSlot] = useState<HTMLDivElement | null>(null);
  const pack = route.name === "pack" ? packs.find((p) => p.pack_id === route.packId) : undefined;
  const language = pack && describeLanguage(pack);
  const status = {
    local: "Local",
    connected: "Connected",
    loading: "Loading",
    offline: "Offline",
    error: "Unavailable",
    unconfigured: "Connect",
  }[phase];
  const [syncing, setSyncing] = useState(false);

  async function handleSyncLocal() {
    if (!connection || syncing) return;
    setSyncing(true);
    try {
      await syncLocalSessionsToOmni(connection, callAuthed);
      onSynced?.();
    } finally {
      setSyncing(false);
    }
  }

  if (route.name === "unit") return <main className="mx-auto max-w-4xl px-4 py-6">{children}</main>;

  return (
    <>
      <button
        type="button"
        className="skip-link"
        onClick={() => document.getElementById("main-content")?.focus()}
      >
        Skip to content
      </button>
      <header className="studio-bar">
        <div className="mx-auto flex max-w-6xl flex-wrap items-center gap-2 px-3 py-2 sm:px-6">
          <a
            className="flex items-center gap-2 font-bold no-underline sm:mr-3"
            aria-label="All languages"
            href={hashForRoute({ name: "packs" })}
          >
            <Languages
              size={32}
              className="rounded-xl bg-[var(--lime)] p-1.5 text-black"
              aria-hidden="true"
            />
            <span className="hidden sm:inline">Bhasa</span>
          </a>
          <label className="language-picker">
            {language?.nativeName && (
              <span lang={pack?.locale} aria-hidden="true">
                {language.nativeName}
              </span>
            )}
            <span className="truncate">{language?.name ?? "Languages"}</span>
            <ChevronDown size={15} aria-hidden="true" />
            <select
              aria-label="Switch language"
              value={pack?.pack_id ?? (route.name === "packs" ? "" : "settings")}
              onChange={(e) => {
                const packId = e.target.value;
                window.location.hash = hashForRoute(packId ? { name: "pack", packId } : { name: "packs" });
              }}
            >
              {route.name !== "pack" && route.name !== "packs" && (
                <option value="settings" disabled>
                  Switch language
                </option>
              )}
              <option value="">All languages</option>
              {packs.map((p) => {
                const lang = describeLanguage(p);
                return (
                  <option key={p.pack_id} value={p.pack_id}>
                    {lang.nativeName} {lang.name}
                  </option>
                );
              })}
            </select>
          </label>
          <div className="learning-tools" ref={setSlot} />
          <div className="ml-auto flex items-center gap-1.5">
            {phase === "connected" && pendingLocalSessions > 0 && connection ? (
              <button
                type="button"
                className="bhasa-btn-ghost text-xs"
                disabled={syncing}
                onClick={() => void handleSyncLocal()}
              >
                {syncing ? "Syncing…" : `Sync ${pendingLocalSessions}`}
              </button>
            ) : (
              <a
                className="flex items-center gap-1.5 px-1 py-2 text-xs no-underline"
                title={hostLabel ?? "Host connection"}
                href="#/connect"
              >
                <span
                  className="size-2 rounded-full"
                  style={{
                    background:
                      phase === "connected"
                        ? "var(--lime)"
                        : phase === "local"
                          ? "#8ecaff"
                          : "var(--accent-amber)",
                  }}
                />
                {status}
              </a>
            )}
            <button
              type="button"
              aria-label="Settings"
              popoverTarget="studio-settings"
              className="bhasa-btn-ghost p-2"
            >
              <Settings size={17} />
            </button>
            <nav
              key={route.name}
              id="studio-settings"
              popover="auto"
              aria-label="Settings"
              className="studio-menu"
            >
              <a href="#/connect">Host connection</a>
              <a href="#/about">About</a>
              <button
                type="button"
                popoverTarget="studio-settings"
                popoverTargetAction="hide"
                onClick={onRefresh}
                disabled={refreshing}
              >
                {refreshing ? "Refreshing…" : "Refresh"}
              </button>
              {mounted && (
                <a href="/app/">
                  <ArrowLeft size={15} /> Back to Omni
                </a>
              )}
            </nav>
          </div>
        </div>
      </header>
      <main id="main-content" tabIndex={-1} className="mx-auto w-full max-w-5xl px-4 py-6 sm:px-6">
        <ToolSlot.Provider value={slot}>{children}</ToolSlot.Provider>
      </main>
    </>
  );
}
