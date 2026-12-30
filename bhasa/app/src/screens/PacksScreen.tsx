import { AlertTriangle, BookOpen, ChevronRight, Link2, WifiOff } from "lucide-react";
import { hashForRoute } from "../lib/router";
import type { SessionState } from "../lib/session";

interface PacksScreenProps {
  session: SessionState;
  onRetry: () => void;
}

export function PacksScreen({ session, onRetry }: PacksScreenProps) {
  if (session.phase === "loading") {
    return (
      <section aria-label="Loading language packs" className="space-y-4">
        <div className="bhasa-cap">Language Packs</div>
        <div className="grid gap-3 sm:grid-cols-2" aria-busy="true">
          {["a", "b"].map((k) => (
            <div key={k} className="bhasa-card h-28 animate-pulse p-4" />
          ))}
        </div>
      </section>
    );
  }

  if (session.phase === "unconfigured") {
    return (
      <section aria-labelledby="unconfigured-heading" className="bhasa-card space-y-4 p-6">
        <div className="flex items-center gap-2.5">
          <Link2 className="h-5 w-5" style={{ color: "var(--lime)" }} aria-hidden="true" />
          <h1 id="unconfigured-heading" className="text-xl font-semibold">
            Connect to your Omni host
          </h1>
        </div>
        <p className="text-sm leading-relaxed" style={{ color: "var(--ink-muted)" }}>
          {session.mounted
            ? "No active Omni session was found in this browser yet. Sign in through Omni or pair Bhasa directly with your host."
            : "Bhasa keeps your language packs, FSRS schedule, and mined sentences on your own Omni host. Pair or sign in to load your packs."}
        </p>
        {session.error && (
          <p className="text-sm" role="alert" style={{ color: "var(--accent-rose)" }}>
            {session.error}
          </p>
        )}
        <div className="flex flex-wrap gap-2.5">
          <a href={hashForRoute({ name: "connect" })} className="bhasa-btn-primary text-sm">
            Connect Host
          </a>
          {session.mounted && (
            <a href="/app/" className="bhasa-btn-ghost text-sm">
              Sign in via Omni
            </a>
          )}
        </div>
      </section>
    );
  }

  return (
    <section aria-labelledby="packs-heading" className="space-y-5">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <p className="bhasa-cap">Zero-AI Practice Packs</p>
          <h1 id="packs-heading" className="mt-1 text-2xl font-semibold tracking-tight">
            Language Packs
          </h1>
        </div>
        {session.diagnostics && (
          <div className="font-mono text-xs" style={{ color: "var(--ink-muted)" }}>
            {session.diagnostics.due_count} due · {session.diagnostics.known_item_ids.length} stabilized
          </div>
        )}
      </div>

      {session.phase === "offline" && (
        <div
          role="status"
          className="bhasa-card flex items-center justify-between gap-3 px-4 py-3 text-sm"
          style={{ borderColor: "color-mix(in srgb, var(--accent-amber) 45%, transparent)" }}
        >
          <div className="flex items-center gap-2.5">
            <WifiOff
              className="h-4 w-4 shrink-0"
              style={{ color: "var(--accent-amber)" }}
              aria-hidden="true"
            />
            <span>
              {session.error || "Offline mode."}
              {session.cachedAt ? ` Cached ${new Date(session.cachedAt).toLocaleString()}.` : ""}
            </span>
          </div>
          <button type="button" className="bhasa-btn-ghost text-xs" onClick={onRetry}>
            Retry
          </button>
        </div>
      )}

      {session.phase === "error" && (
        <div
          role="alert"
          className="bhasa-card flex items-center justify-between gap-3 px-4 py-3 text-sm"
          style={{
            background: "var(--accent-rose-soft)",
            borderColor: "color-mix(in srgb, var(--accent-rose) 45%, transparent)",
            color: "var(--accent-rose)",
          }}
        >
          <div className="flex items-center gap-2.5">
            <AlertTriangle className="h-4 w-4 shrink-0" aria-hidden="true" />
            <span>{session.error || "Could not load packs."}</span>
          </div>
          <button type="button" className="bhasa-btn-ghost text-xs" onClick={onRetry}>
            Retry
          </button>
        </div>
      )}

      {session.packs.length === 0 ? (
        <div className="bhasa-card space-y-2 p-6 text-sm" style={{ color: "var(--ink-muted)" }}>
          <p className="font-medium" style={{ color: "var(--ink)" }}>
            No language packs synced yet
          </p>
          <p>
            Run <code>bhasa packs sync</code> on your host to load the Japanese and Hindi starter packs.
          </p>
        </div>
      ) : (
        <ul className="grid gap-3 sm:grid-cols-2">
          {session.packs.map((pack) => {
            const hints =
              session.diagnostics?.exam_readiness_hint.filter((h) => h.pack_id === pack.pack_id) ?? [];
            return (
              <li key={pack.pack_id}>
                <a
                  href={hashForRoute({ name: "pack", packId: pack.pack_id })}
                  className="bhasa-card flex h-full flex-col justify-between gap-4 p-5 no-underline transition-colors hover:border-white/25"
                  style={{ color: "var(--ink)" }}
                >
                  <div className="flex items-start justify-between gap-3">
                    <div>
                      <div className="flex items-center gap-2">
                        <BookOpen className="h-4 w-4" style={{ color: "var(--lime)" }} aria-hidden="true" />
                        <span className="font-mono text-xs uppercase" style={{ color: "var(--lime)" }}>
                          {pack.locale} · v{pack.version}
                        </span>
                      </div>
                      <h2 className="mt-1.5 text-lg font-semibold">{pack.title}</h2>
                    </div>
                    <ChevronRight
                      className="h-4 w-4 shrink-0"
                      style={{ color: "var(--ink-muted)" }}
                      aria-hidden="true"
                    />
                  </div>

                  <div className="space-y-2">
                    <div
                      className="flex justify-between font-mono text-xs"
                      style={{ color: "var(--ink-muted)" }}
                    >
                      <span>{pack.item_count} items</span>
                      <span>{pack.pack_id}</span>
                    </div>
                    {hints.slice(0, 2).map((h) => (
                      <div key={`${h.pack_id}:${h.level}`} className="flex justify-between font-mono text-xs">
                        <span style={{ color: "var(--ink-muted)" }}>{h.level.toUpperCase()}</span>
                        <span style={{ color: h.ready_for_atma_exam ? "var(--lime)" : "var(--ink-muted)" }}>
                          {h.stable_items}/{h.total_items} ({h.readiness_pct}%)
                        </span>
                      </div>
                    ))}
                  </div>
                </a>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
