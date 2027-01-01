import { ArrowLeft, Compass, Info, Languages, Link2, RefreshCw, UploadCloud, WifiOff } from "lucide-react";
import { type ReactNode, useState } from "react";
import { callAuthed } from "../lib/api";
import { syncLocalSessionsToOmni } from "../lib/localEngine";
import { hashForRoute, type Route } from "../lib/router";
import type { SessionPhase } from "../lib/session";
import type { HostConnection } from "../lib/storage";

interface NavShellProps {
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

const NAV_ITEMS: Array<{ id: Route["name"]; label: string; route: Route; icon: typeof Compass }> = [
  { id: "packs", label: "Languages", route: { name: "packs" }, icon: Compass },
  { id: "connect", label: "Host", route: { name: "connect" }, icon: Link2 },
  { id: "about", label: "About", route: { name: "about" }, icon: Info },
];

export function NavShell({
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
  const activeTab: Route["name"] = route.name === "pack" || route.name === "unit" ? "packs" : route.name;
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

  return (
    <div className="min-h-screen md:flex">
      <a href="#main-content" className="skip-link">
        Skip to content
      </a>

      {/* Desktop sidebar */}
      <aside
        className="hidden md:flex md:w-60 md:shrink-0 md:flex-col md:justify-between md:border-r md:p-5"
        style={{ background: "var(--surface-1)", borderColor: "var(--border-subtle)" }}
      >
        <div className="space-y-6">
          <div className="flex items-center gap-3">
            <div
              className="flex h-10 w-10 items-center justify-center rounded-lg border"
              style={{
                background: "var(--surface-active)",
                borderColor: "color-mix(in srgb, var(--lime) 40%, transparent)",
                color: "var(--lime)",
              }}
              aria-hidden="true"
            >
              <Languages className="h-5 w-5" />
            </div>
            <div>
              <div className="font-semibold tracking-tight">Bhasa</div>
              <div className="bhasa-cap">Language Studio</div>
            </div>
          </div>

          <nav aria-label="Primary navigation" className="space-y-1.5">
            {NAV_ITEMS.map((item) => {
              const Icon = item.icon;
              const current = activeTab === item.id;
              return (
                <a
                  key={item.id}
                  href={hashForRoute(item.route)}
                  aria-current={current ? "page" : undefined}
                  className="flex items-center gap-2.5 rounded-lg px-3 py-2 text-sm font-medium no-underline transition-colors"
                  style={{
                    background: current ? "var(--surface-active)" : "transparent",
                    color: current ? "var(--lime)" : "var(--ink)",
                  }}
                >
                  <Icon className="h-4 w-4" aria-hidden="true" />
                  <span>{item.label}</span>
                </a>
              );
            })}
          </nav>
        </div>

        <div className="space-y-3 border-t pt-4" style={{ borderColor: "var(--border-subtle)" }}>
          <div className="text-xs" style={{ color: "var(--ink-muted)" }}>
            {phase === "offline" ? (
              <span className="inline-flex items-center gap-1.5" style={{ color: "var(--accent-amber)" }}>
                <WifiOff className="h-3.5 w-3.5" aria-hidden="true" />
                Offline mode
              </span>
            ) : phase === "local" ? (
              <div className="space-y-2">
                <span>Standalone · Saved locally</span>
                <a href={hashForRoute({ name: "connect" })} className="bhasa-btn-ghost w-full text-xs">
                  <Link2 className="h-3.5 w-3.5" aria-hidden="true" />
                  Connect Omni
                </a>
              </div>
            ) : hostLabel ? (
              <span className="block truncate">Host: {hostLabel}</span>
            ) : (
              <span>No host paired</span>
            )}
          </div>
          {phase === "connected" && pendingLocalSessions > 0 && connection && (
            <button
              type="button"
              className="bhasa-btn-ghost w-full text-xs"
              disabled={syncing}
              onClick={() => void handleSyncLocal()}
            >
              <UploadCloud className="h-3.5 w-3.5" aria-hidden="true" />
              {syncing ? "Syncing…" : `Sync ${pendingLocalSessions} local sessions`}
            </button>
          )}
          {mounted && (
            <a href="/app/" className="bhasa-btn-ghost w-full text-xs">
              <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
              Back to Omni
            </a>
          )}
        </div>
      </aside>

      {/* Main area */}
      <div className="flex min-w-0 flex-1 flex-col">
        <header
          className="flex items-center justify-between gap-3 border-b px-4 py-3 md:px-6"
          style={{ borderColor: "var(--border-subtle)" }}
        >
          <div className="flex items-center gap-2.5 md:hidden">
            <Languages className="h-5 w-5" style={{ color: "var(--lime)" }} aria-hidden="true" />
            <span className="font-semibold tracking-tight">Bhasa</span>
          </div>
          <div className="hidden md:block">
            <span className="bhasa-cap">
              {mounted ? "Mounted via Omni (/domains/bhasa/)" : "Standalone PWA"}
            </span>
          </div>

          <div className="flex items-center gap-2">
            {mounted && (
              <a href="/app/" className="bhasa-btn-ghost text-xs md:hidden">
                <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
                Omni
              </a>
            )}
            <button
              type="button"
              className="bhasa-btn-ghost text-xs"
              onClick={onRefresh}
              disabled={refreshing}
            >
              <RefreshCw className={`h-3.5 w-3.5 ${refreshing ? "animate-spin" : ""}`} aria-hidden="true" />
              Refresh
            </button>
          </div>
        </header>

        <main id="main-content" className="mx-auto w-full max-w-4xl flex-1 px-4 py-6 pb-24 md:px-6 md:pb-10">
          {children}
        </main>
      </div>

      {/* Mobile bottom navigation */}
      <nav
        aria-label="Mobile navigation"
        className="fixed inset-x-0 bottom-0 z-20 flex border-t md:hidden"
        style={{
          background: "var(--surface-1)",
          borderColor: "var(--border-subtle)",
          paddingBottom: "env(safe-area-inset-bottom)",
        }}
      >
        {NAV_ITEMS.map((item) => {
          const Icon = item.icon;
          const current = activeTab === item.id;
          return (
            <a
              key={item.id}
              href={hashForRoute(item.route)}
              aria-current={current ? "page" : undefined}
              className="flex flex-1 flex-col items-center justify-center gap-1 py-2.5 text-xs font-medium no-underline"
              style={{ color: current ? "var(--lime)" : "var(--ink-muted)" }}
            >
              <Icon className="h-4 w-4" aria-hidden="true" />
              <span>{item.label}</span>
            </a>
          );
        })}
      </nav>
    </div>
  );
}
