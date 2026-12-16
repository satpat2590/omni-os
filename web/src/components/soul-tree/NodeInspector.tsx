import { CheckCircle2, ChevronRight, Clock, ShieldCheck, Sparkles, WifiOff, X } from "lucide-react";
import { useEffect, useState } from "react";
import {
  api,
  type Connection,
  type CreditFilter,
  Offline,
  type SkillTreeActiveTask,
  type SkillTreeNodeDetail,
  type Task,
} from "../../api/client";
import { domainPalette } from "../../theme/domains";
import type { LayoutNode } from "./treeLayout";

export interface NodeInspectorProps {
  conn: Connection;
  node: LayoutNode;
  credit: CreditFilter;
  theme: "dark" | "light";
  canCheckIn: boolean;
  dharmaDocked?: boolean;
  onClose: () => void;
  onCompleteTask: (task: Task) => void;
  onSelectNodeId?: (id: string) => void;
  /** All layout nodes by id so breadcrumb ancestors can be clicked to navigate up the branch. */
  nodesById?: Map<string, LayoutNode>;
}

function formatRecency(iso: string | null | undefined): string {
  if (!iso) return "Awaiting first spark";
  const ts = Date.parse(iso);
  if (Number.isNaN(ts)) return "Awaiting first spark";
  const diffMs = Math.max(0, Date.now() - ts);
  const diffHours = Math.floor(diffMs / 3_600_000);
  if (diffHours < 1) return "Practiced just now";
  if (diffHours < 24) return `Practiced ${diffHours}h ago`;
  const diffDays = Math.floor(diffHours / 24);
  if (diffDays === 1) return "Practiced yesterday";
  if (diffDays < 30) return `Practiced ${diffDays} days ago`;
  const months = Math.floor(diffDays / 30);
  return months === 1 ? "Practiced 1 month ago" : `Practiced ${months} months ago`;
}

function formatCompletionDate(iso: string): string {
  const ts = Date.parse(iso);
  if (Number.isNaN(ts)) return iso;
  return new Intl.DateTimeFormat(undefined, {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  }).format(new Date(ts));
}

function toTaskPayload(item: SkillTreeActiveTask, category: string): Task {
  return {
    id: item.id,
    title: item.title,
    kind: item.kind,
    category,
    is_active: item.is_active,
    due_date: item.due_date,
    progress: item.progress ?? undefined,
    soul_tree_paths: item.soul_tree_paths,
  };
}

function isExternalGuide(connectionName: string | null | undefined, source: string): boolean {
  if (!connectionName?.trim()) return false;
  const lowered = connectionName.trim().toLowerCase();
  if (source === "web" && (lowered === "web" || lowered === "atma web")) return false;
  return true;
}

export function NodeInspector({
  conn,
  node,
  credit,
  theme,
  canCheckIn,
  dharmaDocked = false,
  onClose,
  onCompleteTask,
  onSelectNodeId,
  nodesById,
}: NodeInspectorProps) {
  const [detail, setDetail] = useState<SkillTreeNodeDetail | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [isOffline, setIsOffline] = useState(false);

  const isDark = theme === "dark";
  const palette = domainPalette(node.category);

  // Close on Escape for crisp keyboard ergonomics.
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [onClose]);

  useEffect(() => {
    if (node.kind === "root") {
      setDetail(null);
      setLoading(false);
      setError(null);
      setIsOffline(false);
      return;
    }

    let cancelled = false;
    setLoading(true);
    setError(null);
    setIsOffline(false);
    setDetail(null);

    const req =
      node.kind === "tag" && node.tagId !== null
        ? api.getSkillTreeNode(conn, node.tagId, credit)
        : api.getSkillTreeCategory(conn, node.category, credit);

    req
      .then((res) => {
        if (cancelled) return;
        setDetail(res);
        setLoading(false);
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        if (err instanceof Offline) {
          setIsOffline(true);
          setError("Offline — showing cached Soul Tree summary.");
        } else {
          setError(err instanceof Error ? err.message : "Could not load node details.");
        }
        setLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [conn, credit, node.category, node.kind, node.tagId]);

  const points = detail ? detail.points : node.points;
  const verifiedPoints = detail ? detail.verified_points : node.verifiedPoints;
  const selfVerifiedPoints = detail ? detail.self_verified_points : node.selfVerifiedPoints;
  const unverifiedPoints = detail ? detail.unverified_points : node.unverifiedPoints;
  const lastCompletedAt = detail ? detail.last_completed_at : node.lastCompletedAt;
  const creditSum = Math.max(0, verifiedPoints + selfVerifiedPoints + unverifiedPoints);

  const verifiedPct = creditSum > 0 ? (verifiedPoints / creditSum) * 100 : 0;
  const selfPct = creditSum > 0 ? (selfVerifiedPoints / creditSum) * 100 : 0;
  const unverifiedPct = creditSum > 0 ? (unverifiedPoints / creditSum) * 100 : 0;

  // Build clickable ancestry breadcrumbs (outermost ancestor first -> current node).
  const breadcrumbAncestors = [...node.ancestorIds]
    .reverse()
    .filter((id) => id !== "root")
    .map((id) => nodesById?.get(id))
    .filter((n): n is LayoutNode => Boolean(n));

  const borderSubtle = isDark
    ? "var(--border-subtle, rgba(214, 232, 224, 0.11))"
    : "var(--border-subtle, rgba(22, 36, 28, 0.12))";
  const inkPrimary = isDark ? "var(--ink-primary, #edf3ee)" : "var(--ink-primary, #16201c)";
  const inkSecondary = isDark ? "var(--ink-secondary, #99aba2)" : "var(--ink-secondary, #4c5e56)";
  const inkMuted = isDark ? "var(--ink-muted, #64786e)" : "var(--ink-muted, #74867d)";
  const surfaceGlass = isDark
    ? "var(--surface-glass, rgba(14, 23, 21, 0.88))"
    : "var(--surface-glass, rgba(255, 253, 248, 0.92))";
  const surfaceCard = isDark ? "rgba(21, 36, 32, 0.72)" : "rgba(255, 255, 255, 0.82)";

  // Never collide with the docked right-side Dharma drawer on wide desktop!
  const positionClass = dharmaDocked
    ? "left-4 top-28 bottom-16 w-[min(23.5rem,calc(100vw-2rem))]"
    : "right-4 top-20 bottom-6 w-[min(24.5rem,calc(100vw-2rem))]";

  return (
    <aside
      aria-label={`Inspect ${node.name}`}
      className={`pointer-events-auto absolute z-30 flex flex-col overflow-hidden rounded-2xl border shadow-2xl ${positionClass}`}
      style={{
        background: surfaceGlass,
        borderColor: borderSubtle,
        color: inkPrimary,
        backdropFilter: "blur(20px)",
      }}
    >
      {/* Domain color luminous top accent bar */}
      <div
        className="h-1 w-full shrink-0"
        style={{
          background:
            node.kind === "root"
              ? "linear-gradient(90deg, #34d399, #38bdf8, #fb923c, #facc15)"
              : `linear-gradient(90deg, ${palette.deep}, ${palette.base}, ${palette.core})`,
        }}
      />

      {/* Header */}
      <div
        className="flex items-start justify-between gap-3 border-b px-5 pt-4 pb-3.5"
        style={{ borderColor: borderSubtle }}
      >
        <div className="min-w-0 flex-1">
          {/* Ancestry breadcrumb */}
          {breadcrumbAncestors.length > 0 ? (
            <nav
              aria-label="Branch path"
              className="mb-1 flex flex-wrap items-center gap-1 text-[11px]"
              style={{ color: inkSecondary }}
            >
              {breadcrumbAncestors.map((anc) => (
                <span key={anc.id} className="inline-flex items-center gap-1">
                  <button
                    type="button"
                    className="cursor-pointer border-0 bg-transparent p-0 text-left text-[11px] font-medium hover:underline"
                    style={{ color: inkSecondary, minHeight: "auto" }}
                    onClick={() => onSelectNodeId?.(anc.id)}
                  >
                    {anc.name}
                  </button>
                  <ChevronRight className="h-3 w-3 opacity-60" aria-hidden="true" />
                </span>
              ))}
              <span className="font-medium" style={{ color: isDark ? palette.core : palette.deep }}>
                {node.name}
              </span>
            </nav>
          ) : (
            <div
              className="mb-1 inline-flex items-center gap-1.5 text-[11px] font-medium tracking-wider uppercase"
              style={{ color: isDark ? palette.core : palette.deep }}
            >
              <span className="h-2 w-2 rounded-full" style={{ backgroundColor: palette.base }} />
              {node.kind === "root" ? "Atma Heart" : `${palette.label} Domain`}
            </div>
          )}

          <h2
            className="m-0 truncate text-xl leading-tight font-semibold tracking-tight"
            style={{
              fontFamily: 'var(--font-display, "Fraunces", Georgia, serif)',
              color: inkPrimary,
              textTransform: "none",
              letterSpacing: "-0.01em",
            }}
          >
            {node.name}
          </h2>

          <div className="mt-2 flex flex-wrap items-center gap-3 text-xs">
            <span
              className="inline-flex items-baseline gap-1 text-base font-semibold tabular-nums"
              style={{
                fontFamily: 'var(--font-mono, "JetBrains Mono", monospace)',
                color: isDark ? palette.core : palette.deep,
              }}
            >
              {Math.round(points)}
              <span className="text-[11px] font-normal" style={{ color: inkSecondary }}>
                pts
              </span>
            </span>
            <span className="inline-flex items-center gap-1" style={{ color: inkSecondary }}>
              <Clock className="h-3.5 w-3.5 opacity-75" aria-hidden="true" />
              {formatRecency(lastCompletedAt)}
            </span>
          </div>
        </div>

        <button
          type="button"
          aria-label="Close inspector"
          onClick={onClose}
          className="inline-flex h-8 w-8 shrink-0 cursor-pointer items-center justify-center rounded-lg border transition-colors"
          style={{
            background: "transparent",
            borderColor: borderSubtle,
            color: inkSecondary,
            minHeight: "2rem",
            padding: 0,
          }}
        >
          <X className="h-4 w-4" aria-hidden="true" />
        </button>
      </div>

      {/* Scrollable body */}
      <div className="flex-1 space-y-5 overflow-y-auto px-5 py-4">
        {/* Dokim Credit Breakdown Bar */}
        <section aria-label="Dokim credit breakdown">
          <div
            className="mb-1.5 flex items-center justify-between text-[11px] font-medium tracking-wide uppercase"
            style={{ color: inkMuted }}
          >
            <span className="inline-flex items-center gap-1">
              <ShieldCheck className="h-3.5 w-3.5" aria-hidden="true" />
              Dokim Credit
            </span>
            <span className="tabular-nums" style={{ fontFamily: "var(--font-mono, monospace)" }}>
              {detail ? detail.completed_tasks : node.completedTasks} check-ins
            </span>
          </div>

          <div
            className="flex h-2.5 w-full overflow-hidden rounded-full"
            style={{ background: isDark ? "rgba(214, 232, 224, 0.08)" : "rgba(22, 36, 28, 0.08)" }}
            role="img"
            aria-label={`Verified ${Math.round(verifiedPoints)}, Self-verified ${Math.round(selfVerifiedPoints)}, Unverified ${Math.round(unverifiedPoints)} points`}
          >
            {verifiedPct > 0 && (
              <div
                style={{ width: `${verifiedPct}%`, backgroundColor: "#34d399" }}
                title={`Verified: ${Math.round(verifiedPoints)} pts`}
              />
            )}
            {selfPct > 0 && (
              <div
                style={{ width: `${selfPct}%`, backgroundColor: "#38bdf8" }}
                title={`Self-verified: ${Math.round(selfVerifiedPoints)} pts`}
              />
            )}
            {unverifiedPct > 0 && (
              <div
                style={{ width: `${unverifiedPct}%`, backgroundColor: "#94a3b8" }}
                title={`Unverified: ${Math.round(unverifiedPoints)} pts`}
              />
            )}
          </div>

          <div className="mt-2 grid grid-cols-3 gap-2 text-xs">
            <div
              className="rounded-lg border px-2.5 py-1.5"
              style={{ background: surfaceCard, borderColor: borderSubtle }}
            >
              <div className="flex items-center gap-1 text-[10px] uppercase" style={{ color: inkMuted }}>
                <span className="h-1.5 w-1.5 rounded-full bg-emerald-400" />
                Verified
              </div>
              <div
                className="mt-0.5 font-semibold tabular-nums"
                style={{ fontFamily: "var(--font-mono, monospace)" }}
              >
                {Math.round(verifiedPoints)}
              </div>
            </div>
            <div
              className="rounded-lg border px-2.5 py-1.5"
              style={{ background: surfaceCard, borderColor: borderSubtle }}
            >
              <div className="flex items-center gap-1 text-[10px] uppercase" style={{ color: inkMuted }}>
                <span className="h-1.5 w-1.5 rounded-full bg-sky-400" />
                Self
              </div>
              <div
                className="mt-0.5 font-semibold tabular-nums"
                style={{ fontFamily: "var(--font-mono, monospace)" }}
              >
                {Math.round(selfVerifiedPoints)}
              </div>
            </div>
            <div
              className="rounded-lg border px-2.5 py-1.5"
              style={{ background: surfaceCard, borderColor: borderSubtle }}
            >
              <div className="flex items-center gap-1 text-[10px] uppercase" style={{ color: inkMuted }}>
                <span className="h-1.5 w-1.5 rounded-full bg-slate-400" />
                Unverified
              </div>
              <div
                className="mt-0.5 font-semibold tabular-nums"
                style={{ fontFamily: "var(--font-mono, monospace)" }}
              >
                {Math.round(unverifiedPoints)}
              </div>
            </div>
          </div>
        </section>

        {/* Loading / Offline / Error state */}
        {loading && (
          <div className="space-y-2.5 py-2" aria-live="polite">
            <div
              className="h-10 animate-pulse rounded-xl"
              style={{ background: isDark ? "rgba(214,232,224,0.06)" : "rgba(22,36,28,0.06)" }}
            />
            <div
              className="h-14 animate-pulse rounded-xl"
              style={{ background: isDark ? "rgba(214,232,224,0.05)" : "rgba(22,36,28,0.05)" }}
            />
          </div>
        )}

        {error && (
          <div
            role="status"
            className="flex items-center gap-2 rounded-xl border px-3 py-2 text-xs"
            style={{
              background: isDark ? "rgba(251, 146, 60, 0.08)" : "rgba(251, 146, 60, 0.12)",
              borderColor: "rgba(251, 146, 60, 0.35)",
              color: isDark ? "#fed7aa" : "#9a3412",
            }}
          >
            {isOffline && <WifiOff className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />}
            <span>{error}</span>
          </div>
        )}

        {/* Active Tasks under this branch */}
        {detail && (
          <section aria-label="Active tasks">
            <div
              className="mb-2 flex items-center justify-between text-[11px] font-medium tracking-wide uppercase"
              style={{ color: inkMuted }}
            >
              <span>Active Tasks</span>
              <span className="tabular-nums" style={{ fontFamily: "var(--font-mono, monospace)" }}>
                {detail.active_tasks.length}
              </span>
            </div>

            {detail.active_tasks.length === 0 ? (
              <p
                className="m-0 rounded-xl border px-3.5 py-3 text-xs"
                style={{ borderColor: borderSubtle, color: inkSecondary }}
              >
                No active tasks are cultivating this branch right now.
              </p>
            ) : (
              <ul className="m-0 list-none space-y-2 p-0">
                {detail.active_tasks.map((task) => {
                  const canCompleteNow = canCheckIn && (task.progress ? task.progress.can_check_in : true);
                  return (
                    <li
                      key={task.id}
                      className="flex items-center justify-between gap-2.5 rounded-xl border px-3 py-2.5"
                      style={{ background: surfaceCard, borderColor: borderSubtle }}
                    >
                      <div className="min-w-0 flex-1">
                        <div className="truncate text-sm font-medium">{task.title}</div>
                        <div
                          className="mt-0.5 flex flex-wrap items-center gap-2 text-[11px]"
                          style={{ color: inkSecondary }}
                        >
                          <span className="capitalize">{task.kind}</span>
                          {task.progress && (
                            <span
                              className="tabular-nums"
                              style={{ fontFamily: "var(--font-mono, monospace)" }}
                            >
                              {task.progress.done}/{task.progress.target}
                            </span>
                          )}
                          {task.due_date && <span>Due {task.due_date}</span>}
                        </div>
                      </div>

                      {canCheckIn && (
                        <button
                          type="button"
                          disabled={!canCompleteNow}
                          onClick={() => onCompleteTask(toTaskPayload(task, node.category))}
                          className="inline-flex shrink-0 cursor-pointer items-center gap-1 rounded-lg border px-2.5 py-1.5 text-xs font-medium transition-opacity disabled:cursor-default disabled:opacity-45"
                          style={{
                            background: isDark ? `${palette.base}22` : `${palette.base}26`,
                            borderColor: `${palette.base}66`,
                            color: isDark ? palette.core : palette.deep,
                            minHeight: "2rem",
                          }}
                        >
                          <CheckCircle2 className="h-3.5 w-3.5" aria-hidden="true" />
                          Complete
                        </button>
                      )}
                    </li>
                  );
                })}
              </ul>
            )}
          </section>
        )}

        {/* Recent Check-Ins */}
        {detail && (
          <section aria-label="Recent check-ins">
            <div
              className="mb-2 flex items-center justify-between text-[11px] font-medium tracking-wide uppercase"
              style={{ color: inkMuted }}
            >
              <span>Recent Check-Ins</span>
              <span className="tabular-nums" style={{ fontFamily: "var(--font-mono, monospace)" }}>
                {detail.recent_completions.length}
              </span>
            </div>

            {detail.recent_completions.length === 0 ? (
              <p
                className="m-0 rounded-xl border px-3.5 py-3 text-xs"
                style={{ borderColor: borderSubtle, color: inkSecondary }}
              >
                No check-ins have illuminated this node under the current credit filter yet.
              </p>
            ) : (
              <ul className="m-0 list-none space-y-2 p-0">
                {detail.recent_completions.map((comp) => {
                  const creditColor =
                    comp.credit_state === "verified"
                      ? "#34d399"
                      : comp.credit_state === "self_verified"
                        ? "#38bdf8"
                        : "#94a3b8";
                  const creditLabel =
                    comp.credit_state === "verified"
                      ? "Verified"
                      : comp.credit_state === "self_verified"
                        ? "Self-verified"
                        : "Unverified";

                  return (
                    <li
                      key={comp.id}
                      className="rounded-xl border px-3 py-2.5"
                      style={{ background: surfaceCard, borderColor: borderSubtle }}
                    >
                      <div className="flex items-start justify-between gap-2">
                        <div className="min-w-0 flex-1 text-sm font-medium">{comp.task_title}</div>
                        <span
                          className="shrink-0 text-xs font-semibold tabular-nums"
                          style={{
                            fontFamily: "var(--font-mono, monospace)",
                            color: isDark ? palette.core : palette.deep,
                          }}
                        >
                          +{Math.round(comp.points)}
                        </span>
                      </div>

                      <div
                        className="mt-1 flex flex-wrap items-center gap-1.5 text-[11px]"
                        style={{ color: inkSecondary }}
                      >
                        <span>{formatCompletionDate(comp.completed_at)}</span>
                        <span
                          className="inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[10px] font-medium"
                          style={{
                            borderColor: `${creditColor}55`,
                            color: isDark ? creditColor : inkPrimary,
                          }}
                        >
                          {comp.credit_state === "verified" && (
                            <Sparkles className="h-2.5 w-2.5" aria-hidden="true" />
                          )}
                          {creditLabel}
                        </span>
                        {isExternalGuide(comp.connection_name, comp.source) && (
                          <span
                            className="rounded-full border px-2 py-0.5 text-[10px]"
                            style={{ borderColor: borderSubtle, color: inkSecondary }}
                          >
                            via {comp.connection_name}
                          </span>
                        )}
                      </div>

                      {comp.notes && (
                        <p
                          className="mt-1.5 mb-0 text-xs whitespace-pre-wrap"
                          style={{ color: inkSecondary }}
                        >
                          {comp.notes}
                        </p>
                      )}
                    </li>
                  );
                })}
              </ul>
            )}
          </section>
        )}

        {/* Root heart summary hint */}
        {node.kind === "root" && (
          <p
            className="m-0 rounded-xl border px-3.5 py-3 text-xs leading-relaxed"
            style={{ borderColor: borderSubtle, color: inkSecondary }}
          >
            The Atma Heart reflects the living sum of every practice across your canopy. Select any domain
            bough or glowing leaf to explore its active tasks and Dokim check-in history.
          </p>
        )}
      </div>
    </aside>
  );
}
