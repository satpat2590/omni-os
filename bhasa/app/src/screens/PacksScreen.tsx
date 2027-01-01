import { AlertTriangle, CheckCircle2, ChevronRight, Compass, Link2, WifiOff } from "lucide-react";
import { resolveDharmaTaskForPack } from "../components/StudyContext";
import { describeLanguage, formatLevelBadge } from "../lib/roadmap";
import { hashForRoute } from "../lib/router";
import type { SessionState } from "../lib/session";

interface PacksScreenProps {
  session: SessionState;
  onRetry: () => void;
}

const PRIORITY_ORDER = ["ja", "hi"];

export function PacksScreen({ session, onRetry }: PacksScreenProps) {
  if (session.phase === "loading") {
    return (
      <section aria-label="Loading language roadmaps" className="space-y-4">
        <div className="bhasa-cap">Language Roadmaps</div>
        <div className="grid gap-3 sm:grid-cols-2" aria-busy="true">
          {["a", "b"].map((k) => (
            <div key={k} className="bhasa-card h-36 animate-pulse p-5" />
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
            : "Bhasa keeps your language roadmaps, FSRS review schedule, and Dharma goal links on your own Omni host. Sign in or pair to start learning."}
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

  const orderedLanguages = [...session.packs].sort((a, b) => {
    const ai = PRIORITY_ORDER.indexOf(a.pack_id);
    const bi = PRIORITY_ORDER.indexOf(b.pack_id);
    if (ai !== -1 || bi !== -1) {
      return (ai === -1 ? 99 : ai) - (bi === -1 ? 99 : bi);
    }
    return a.title.localeCompare(b.title);
  });

  return (
    <section aria-labelledby="languages-heading" className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <p className="bhasa-cap">Guided Learning Paths</p>
          <h1 id="languages-heading" className="mt-1 text-2xl font-semibold tracking-tight">
            Language Roadmaps
          </h1>
          <p className="mt-1 text-sm" style={{ color: "var(--ink-muted)" }}>
            Follow step-by-step units from script and core words to stories, shadowing, and Dharma goals.
          </p>
        </div>
        {session.diagnostics && (
          <div
            className="rounded-lg border px-3 py-1.5 font-mono text-xs"
            style={{
              background: "var(--surface-1)",
              borderColor: "var(--border-subtle)",
              color: session.diagnostics.due_count > 0 ? "var(--lime)" : "var(--ink-muted)",
            }}
          >
            {session.diagnostics.due_count} due today · {session.diagnostics.known_item_ids.length} stabilized
          </div>
        )}
      </div>

      {session.phase === "local" && (
        <div
          role="status"
          className="bhasa-card flex flex-wrap items-center justify-between gap-3 px-4 py-2.5 text-xs"
          style={{ borderColor: "rgba(159, 232, 112, 0.28)" }}
        >
          <span style={{ color: "var(--ink-muted)" }}>
            Standalone local mode · Progress saves on this device. Connect an Omni host anytime to link Dharma
            goals and Atma Soul Tree skill tests.
          </span>
          <a href={hashForRoute({ name: "connect" })} className="bhasa-btn-ghost text-xs">
            <Link2 className="h-3.5 w-3.5" aria-hidden="true" />
            Connect Omni
          </a>
        </div>
      )}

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
            <span>{session.error || "Could not load languages."}</span>
          </div>
          <button type="button" className="bhasa-btn-ghost text-xs" onClick={onRetry}>
            Retry
          </button>
        </div>
      )}

      {orderedLanguages.length === 0 ? (
        <div className="bhasa-card space-y-2 p-6 text-sm" style={{ color: "var(--ink-muted)" }}>
          <p className="font-medium" style={{ color: "var(--ink)" }}>
            No languages loaded on your host yet
          </p>
          <p>
            Sync your host’s language curricula (<code>bhasa packs sync</code>) to enable the Japanese and
            Hindi roadmaps.
          </p>
        </div>
      ) : (
        <ul className="grid gap-4 sm:grid-cols-2">
          {orderedLanguages.map((pack) => {
            const lang = describeLanguage(pack);
            const hints =
              session.diagnostics?.exam_readiness_hint.filter((h) => h.pack_id === pack.pack_id) ?? [];
            const totalItems =
              hints.reduce((acc, h) => acc + h.total_items, 0) || Math.max(pack.item_count, 1);
            const learnedItems = hints.reduce((acc, h) => acc + (h.learned_items ?? h.stable_items), 0);
            const overallPct = Math.min(100, Math.round((100 * learnedItems) / totalItems));
            const activeStage = hints.find((h) => !h.ready_for_atma_exam) ?? hints[hints.length - 1] ?? null;
            const linkedTask = session.connection
              ? resolveDharmaTaskForPack(session.connection, pack.pack_id, session.dharmaTasks)
              : undefined;

            return (
              <li key={pack.pack_id}>
                <a
                  href={hashForRoute({ name: "pack", packId: pack.pack_id })}
                  data-language={pack.pack_id}
                  className="language-cover bhasa-card flex h-full flex-col justify-between gap-4 p-5 no-underline transition-colors hover:border-white/25"
                  style={{ color: "var(--ink)" }}
                >
                  <div className="landscape">
                    <span lang={pack.locale} dir="auto">
                      {lang.nativeName}
                    </span>
                    <svg
                      className="w-full"
                      aria-hidden="true"
                      viewBox="0 0 420 96"
                      preserveAspectRatio="xMidYMid slice"
                    >
                      <circle cx="310" cy="46" r="30" fill="currentColor" />
                      <path d="M0 72 Q90 1 180 50 T420 30 V100 H0Z" fill="currentColor" opacity=".34" />
                      <path d="M0 82 Q70 108 175 63 T420 67 V100 H0Z" fill="currentColor" opacity=".55" />
                      <path d="M0 65 Q65 46 180 80 T420 52 V100 H0Z" fill="var(--surface-1)" />
                      <g fill="none" stroke="var(--surface-1)" strokeWidth="2.5" strokeLinecap="round">
                        <path d="M216 24q7 0 10 6q3-6 10-6M242 38q5 0 7 4q2-4 7-4" />
                      </g>
                    </svg>
                  </div>
                  <div className="space-y-2">
                    <div className="flex items-start justify-between gap-3">
                      <div className="space-y-1">
                        <div className="flex flex-wrap items-center gap-2">
                          {linkedTask && (
                            <span
                              className="inline-flex items-center gap-1 font-mono text-xs"
                              style={{ color: "var(--lime)" }}
                            >
                              <CheckCircle2 className="h-3 w-3" aria-hidden="true" />
                              {linkedTask.title}
                            </span>
                          )}
                        </div>
                        <h2 className="text-xl font-semibold">{lang.name}</h2>
                      </div>
                      <ChevronRight
                        className="mt-1 h-4 w-4 shrink-0"
                        style={{ color: "var(--ink-muted)" }}
                        aria-hidden="true"
                      />
                    </div>
                    <p className="text-xs leading-relaxed" style={{ color: "var(--ink-muted)" }}>
                      {lang.tagline}
                    </p>
                  </div>

                  <div className="space-y-2.5">
                    <div className="space-y-1.5">
                      <div className="flex justify-between font-mono text-xs">
                        <span style={{ color: "var(--ink-muted)" }}>
                          {learnedItems} of {pack.item_count} learned
                        </span>
                        <span style={{ color: overallPct > 0 ? "var(--lime)" : "var(--ink-muted)" }}>
                          {overallPct}%
                        </span>
                      </div>
                      <div
                        className="h-1.5 w-full overflow-hidden rounded-full"
                        style={{ background: "var(--surface-2)" }}
                      >
                        <div
                          className="h-full rounded-full transition-all"
                          style={{
                            width: `${overallPct}%`,
                            background: "var(--lime)",
                          }}
                        />
                      </div>
                    </div>

                    <div className="flex flex-wrap items-center justify-between gap-2 pt-1 text-xs">
                      <span
                        className="inline-flex items-center gap-1.5"
                        style={{ color: "var(--ink-muted)" }}
                      >
                        <Compass
                          className="h-3.5 w-3.5"
                          style={{ color: "var(--lime)" }}
                          aria-hidden="true"
                        />
                        {activeStage
                          ? `Current gate · ${formatLevelBadge(activeStage.level)} (${activeStage.readiness_pct}%)`
                          : `${pack.item_count} roadmap items`}
                      </span>
                      <span className="font-medium" style={{ color: "var(--lime)" }}>
                        Open roadmap →
                      </span>
                    </div>
                  </div>
                </a>
              </li>
            );
          })}
        </ul>
      )}

      <div
        className="bhasa-card flex flex-wrap items-center justify-between gap-3 px-5 py-4 text-xs"
        style={{ color: "var(--ink-muted)" }}
      >
        <span>
          <strong style={{ color: "var(--ink)" }}>Growing language catalog:</strong> Japanese and Hindi lead
          today’s roadmaps; every new language added to your Omni host renders its own step-by-step roadmap
          automatically.
        </span>
      </div>
    </section>
  );
}
