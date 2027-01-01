import {
  ArrowUpLeft,
  CheckCircle2,
  ChevronRight,
  Clock,
  FolderTree,
  Link2,
  Search,
  ShieldCheck,
  Sparkles,
  WifiOff,
  X,
} from "lucide-react";
import { useEffect, useMemo, useState } from "react";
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
import { SecondHomeSwitch } from "../TaskHomes";
import {
  type CatalogNode,
  formatCompactCount,
  formatRecency,
  getAncestryTrail,
  type SoulTreeIndex,
} from "./treeIndex";

export interface NodeInspectorProps {
  conn: Connection;
  node: CatalogNode;
  index: SoulTreeIndex;
  focusRootId: string;
  credit: CreditFilter;
  theme: "dark" | "light";
  canCheckIn: boolean;
  dharmaDocked?: boolean;
  onClose: () => void;
  onCompleteTask: (task: Task) => void;
  /** Called after a task's second home was switched. Without it, the switch is not offered. */
  onTaskChanged?: (task: Task) => void;
  onSelectNodeId?: (id: string) => void;
  onDrillDown?: (id: string) => void;
  onStepUp?: () => void;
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
  index,
  focusRootId,
  credit,
  theme,
  canCheckIn,
  dharmaDocked = false,
  onClose,
  onCompleteTask,
  onTaskChanged,
  onSelectNodeId,
  onDrillDown,
  onStepUp,
}: NodeInspectorProps) {
  const [detail, setDetail] = useState<SkillTreeNodeDetail | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [isOffline, setIsOffline] = useState(false);
  const [childFilterState, setChildFilterState] = useState<{ nodeId: string; query: string }>({
    nodeId: node.id,
    query: "",
  });
  const childFilter = childFilterState.nodeId === node.id ? childFilterState.query : "";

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

  async function secondHomeChanged(task: Task) {
    onTaskChanged?.(task);
    if (node.tagId === null) return;
    try {
      const fresh = await api.getSkillTreeNode(conn, node.tagId, credit);
      setDetail((current) => (current?.tag_id === fresh.tag_id ? fresh : current));
    } catch {
      // The change is saved; the page catches up the next time it is opened.
    }
  }

  const home = node.secondHome;
  const homePalette = domainPalette(home?.category);
  const homeNode = home?.tagId != null ? index.byTagId.get(home.tagId) : undefined;
  const ownPoints = detail ? detail.points : node.points;
  const homePoints = detail ? (detail.second_home?.points ?? 0) : (home?.points ?? 0);
  // A two-home node's page is about everything done on it; each category counts only its own share.
  const points = ownPoints + homePoints;
  const verifiedPoints = detail
    ? detail.verified_points + (detail.second_home?.verified_points ?? 0)
    : node.verifiedPoints;
  const selfVerifiedPoints = detail
    ? detail.self_verified_points + (detail.second_home?.self_verified_points ?? 0)
    : node.selfVerifiedPoints;
  const unverifiedPoints = detail
    ? detail.unverified_points + (detail.second_home?.unverified_points ?? 0)
    : node.unverifiedPoints;
  const lastCompletedAt = detail ? detail.last_completed_at : node.lastCompletedAt;
  const creditSum = Math.max(0, verifiedPoints + selfVerifiedPoints + unverifiedPoints);

  const verifiedPct = creditSum > 0 ? (verifiedPoints / creditSum) * 100 : 0;
  const selfPct = creditSum > 0 ? (selfVerifiedPoints / creditSum) * 100 : 0;
  const unverifiedPct = creditSum > 0 ? (unverifiedPoints / creditSum) * 100 : 0;

  // Global ancestry breadcrumbs (excluding root & self).
  const breadcrumbAncestors = useMemo(() => {
    const trail = getAncestryTrail(index, node.id);
    return trail.filter((n) => n.id !== "root" && n.id !== node.id);
  }, [index, node.id]);

  // Direct sub-branches sorted by points -> active tasks -> descendant volume -> name.
  const directChildren = useMemo(() => {
    const list: CatalogNode[] = [];
    for (const cid of node.childIds) {
      const child = index.byId.get(cid);
      if (child) list.push(child);
    }
    list.sort((a, b) => {
      if (b.points !== a.points) return b.points - a.points;
      if (b.activeTasks !== a.activeTasks) return b.activeTasks - a.activeTasks;
      if (b.descendantCount !== a.descendantCount) return b.descendantCount - a.descendantCount;
      return a.name.localeCompare(b.name);
    });
    return list;
  }, [index, node.childIds]);

  const filteredChildren = useMemo(() => {
    const q = childFilter.trim().toLowerCase();
    if (!q) return directChildren.slice(0, 24);
    return directChildren.filter((c) => c.nameLower.includes(q)).slice(0, 24);
  }, [childFilter, directChildren]);

  const isFocusedScope = node.id === focusRootId;
  const canDrillInto = node.childIds.length > 0 && !isFocusedScope;
  const parentNode = node.parentId ? index.byId.get(node.parentId) : undefined;

  const surfaceCard = isDark ? "rgba(25, 27, 26, 0.85)" : "rgba(255, 255, 255, 0.9)";

  // Never collide with the docked right-side Dharma drawer on wide desktop.
  const positionClass = dharmaDocked
    ? "left-4 top-28 bottom-16 w-[min(23.5rem,calc(100vw-2rem))]"
    : "right-4 top-20 bottom-6 w-[min(24.5rem,calc(100vw-2rem))]";

  return (
    <aside
      aria-label={`Inspect ${node.name}`}
      className={`pointer-events-auto absolute z-30 flex flex-col overflow-hidden rounded-xl border shadow-2xl ${positionClass}`}
      style={{
        background: "var(--surface-glass-strong)",
        borderColor: "var(--border-subtle)",
        color: "var(--ink-primary)",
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
        style={{ borderColor: "var(--border-subtle)" }}
      >
        <div className="min-w-0 flex-1">
          {breadcrumbAncestors.length > 0 ? (
            <nav
              aria-label="Branch path"
              className="mb-1 flex flex-wrap items-center gap-1 text-[11px]"
              style={{ color: "var(--ink-secondary)" }}
            >
              {breadcrumbAncestors.map((anc) => (
                <span key={anc.id} className="inline-flex items-center gap-1">
                  <button
                    type="button"
                    className="cursor-pointer border-0 bg-transparent p-0 text-left text-[11px] font-medium hover:underline"
                    style={{ color: "var(--ink-secondary)", minHeight: "auto" }}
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

          {home && (
            <div
              className="mb-1 flex flex-wrap items-center gap-1 text-[11px]"
              style={{ color: "var(--ink-secondary)" }}
            >
              <Link2 className="h-3 w-3" aria-hidden="true" />
              <span>Also in</span>
              <button
                type="button"
                disabled={!homeNode}
                className="cursor-pointer border-0 bg-transparent p-0 text-left text-[11px] font-medium hover:underline disabled:cursor-default disabled:no-underline"
                style={{ color: isDark ? homePalette.core : homePalette.deep, minHeight: "auto" }}
                onClick={() => homeNode && onSelectNodeId?.(homeNode.id)}
              >
                {[homePalette.label, ...home.path].join(" › ")}
              </button>
            </div>
          )}

          <h2
            className="m-0 truncate text-xl leading-tight font-semibold tracking-tight"
            style={{
              fontFamily: 'var(--font-display, "Space Grotesk Variable", sans-serif)',
              color: "var(--ink-primary)",
              textTransform: "none",
              letterSpacing: "-0.03em",
            }}
          >
            {node.name}
          </h2>

          <div className="mt-2 flex flex-wrap items-center gap-3 text-xs">
            <span
              className="inline-flex items-baseline gap-1 font-mono text-base font-semibold tabular-nums"
              style={{ color: isDark ? palette.core : palette.deep }}
            >
              {Math.round(points)}
              <span className="text-[11px] font-normal" style={{ color: "var(--ink-secondary)" }}>
                pts
              </span>
            </span>
            <span className="inline-flex items-center gap-1" style={{ color: "var(--ink-secondary)" }}>
              <Clock className="h-3.5 w-3.5 opacity-75" aria-hidden="true" />
              {formatRecency(lastCompletedAt, "long")}
            </span>
          </div>

          {/* Subtree Drill-Down Action Bar */}
          {(canDrillInto || (isFocusedScope && parentNode)) && (
            <div className="mt-3 flex flex-wrap items-center gap-2">
              {canDrillInto && onDrillDown && (
                <button
                  type="button"
                  onClick={() => onDrillDown(node.id)}
                  className="inline-flex cursor-pointer items-center gap-1.5 rounded-lg border px-3 py-1.5 text-xs font-medium transition-colors"
                  style={{
                    background: "var(--surface-active)",
                    borderColor: "var(--lime)",
                    color: "var(--lime)",
                    minHeight: "1.9rem",
                  }}
                >
                  <FolderTree className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>Explore subtree ({formatCompactCount(node.descendantCount)})</span>
                </button>
              )}
              {isFocusedScope && parentNode && onStepUp && (
                <button
                  type="button"
                  onClick={onStepUp}
                  className="sanctuary-btn-ghost px-2.5 py-1 text-xs"
                  style={{ minHeight: "1.9rem" }}
                >
                  <ArrowUpLeft className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>Up to {parentNode.name}</span>
                </button>
              )}
            </div>
          )}
        </div>

        <button
          type="button"
          aria-label="Close inspector"
          onClick={onClose}
          className="inline-flex h-8 w-8 shrink-0 cursor-pointer items-center justify-center rounded-lg border transition-colors"
          style={{
            background: "transparent",
            borderColor: "var(--border-subtle)",
            color: "var(--ink-secondary)",
            minHeight: "2rem",
            padding: 0,
          }}
        >
          <X className="h-4 w-4" aria-hidden="true" />
        </button>
      </div>

      {/* Scrollable body */}
      <div className="flex-1 space-y-5 overflow-y-auto px-5 py-4">
        {home && (
          <section aria-label="Where its points go">
            <p className="m-0 text-xs" style={{ color: "var(--ink-secondary)" }}>
              Builds {palette.label} and {homePalette.label}. Points are split equally.
            </p>
            {points > 0 && (
              <>
                <div
                  className="mt-2 flex h-2 overflow-hidden rounded-full"
                  style={{ background: "var(--border-subtle)" }}
                  aria-hidden="true"
                >
                  <span style={{ width: `${(ownPoints / points) * 100}%`, background: palette.base }} />
                  <span style={{ width: `${(homePoints / points) * 100}%`, background: homePalette.base }} />
                </div>
                <div className="mt-1 flex justify-between font-mono text-[11px] tabular-nums">
                  <span style={{ color: isDark ? palette.core : palette.deep }}>
                    {palette.label} {Math.round(ownPoints)}
                  </span>
                  <span style={{ color: isDark ? homePalette.core : homePalette.deep }}>
                    {homePalette.label} {Math.round(homePoints)}
                  </span>
                </div>
              </>
            )}
          </section>
        )}

        {/* Dokim Credit Breakdown Bar */}
        <section aria-label="Dokim credit breakdown">
          <div
            className="mb-1.5 flex items-center justify-between text-[11px] font-medium tracking-wide uppercase"
            style={{ color: "var(--ink-muted)" }}
          >
            <span className="inline-flex items-center gap-1">
              <ShieldCheck className="h-3.5 w-3.5" aria-hidden="true" />
              Dokim Credit
            </span>
            <span className="font-mono tabular-nums">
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
              style={{ background: surfaceCard, borderColor: "var(--border-subtle)" }}
            >
              <div
                className="flex items-center gap-1 text-[10px] uppercase"
                style={{ color: "var(--ink-muted)" }}
              >
                <span className="h-1.5 w-1.5 rounded-full bg-emerald-400" />
                Verified
              </div>
              <div className="mt-0.5 font-mono font-semibold tabular-nums">{Math.round(verifiedPoints)}</div>
            </div>
            <div
              className="rounded-lg border px-2.5 py-1.5"
              style={{ background: surfaceCard, borderColor: "var(--border-subtle)" }}
            >
              <div
                className="flex items-center gap-1 text-[10px] uppercase"
                style={{ color: "var(--ink-muted)" }}
              >
                <span className="h-1.5 w-1.5 rounded-full bg-sky-400" />
                Self
              </div>
              <div className="mt-0.5 font-mono font-semibold tabular-nums">
                {Math.round(selfVerifiedPoints)}
              </div>
            </div>
            <div
              className="rounded-lg border px-2.5 py-1.5"
              style={{ background: surfaceCard, borderColor: "var(--border-subtle)" }}
            >
              <div
                className="flex items-center gap-1 text-[10px] uppercase"
                style={{ color: "var(--ink-muted)" }}
              >
                <span className="h-1.5 w-1.5 rounded-full bg-slate-400" />
                Unverified
              </div>
              <div className="mt-0.5 font-mono font-semibold tabular-nums">
                {Math.round(unverifiedPoints)}
              </div>
            </div>
          </div>
        </section>

        {/* Sub-branches navigator (drill directly down large hierarchies) */}
        {directChildren.length > 0 && (
          <section aria-label="Sub-branches">
            <div
              className="mb-2 flex items-center justify-between text-[11px] font-medium tracking-wide uppercase"
              style={{ color: "var(--ink-muted)" }}
            >
              <span>Sub-Branches</span>
              <span className="font-mono tabular-nums">
                {directChildren.length} direct · {formatCompactCount(node.descendantCount)} total
              </span>
            </div>

            {directChildren.length > 8 && (
              <div
                className="mb-2 flex items-center gap-1.5 rounded-lg border px-2.5 py-1.5"
                style={{ background: surfaceCard, borderColor: "var(--border-subtle)" }}
              >
                <Search className="h-3.5 w-3.5 shrink-0 opacity-60" aria-hidden="true" />
                <input
                  type="search"
                  value={childFilter}
                  onChange={(e) => setChildFilterState({ nodeId: node.id, query: e.target.value })}
                  placeholder={`Filter ${directChildren.length} branches…`}
                  aria-label={`Filter sub-branches of ${node.name}`}
                  className="m-0 w-full border-0 bg-transparent p-0 text-xs outline-none"
                  style={{ color: "var(--ink-primary)" }}
                />
              </div>
            )}

            {filteredChildren.length === 0 ? (
              <p
                className="m-0 rounded-xl border px-3 py-2 text-xs"
                style={{ borderColor: "var(--border-subtle)", color: "var(--ink-muted)" }}
              >
                No sub-branches match “{childFilter.trim()}”.
              </p>
            ) : (
              <ul className="m-0 list-none space-y-1.5 p-0">
                {filteredChildren.map((child) => {
                  const cPal = domainPalette(child.category);
                  const hasKids = child.childIds.length > 0;
                  return (
                    <li
                      key={child.id}
                      className="flex items-center gap-1.5 rounded-xl border px-2.5 py-1.5 transition-colors"
                      style={{ background: surfaceCard, borderColor: "var(--border-subtle)" }}
                    >
                      <button
                        type="button"
                        onClick={() => onSelectNodeId?.(child.id)}
                        className="flex min-w-0 flex-1 cursor-pointer items-center justify-between gap-2 border-0 bg-transparent p-0 text-left text-xs"
                        style={{ color: "var(--ink-primary)", minHeight: "1.65rem" }}
                      >
                        <span className="flex min-w-0 items-center gap-2">
                          <span
                            className="h-2 w-2 shrink-0 rounded-full"
                            style={{
                              backgroundColor: child.isLit ? cPal.base : "transparent",
                              border: child.isLit ? `1px solid ${cPal.core}` : `1.5px solid ${cPal.base}88`,
                            }}
                          />
                          <span className="truncate font-medium">{child.name}</span>
                        </span>
                        <span className="flex shrink-0 items-center gap-2 font-mono text-[11px] tabular-nums">
                          {child.descendantCount > 0 && (
                            <span style={{ color: "var(--ink-muted)" }}>
                              +{formatCompactCount(child.descendantCount)}
                            </span>
                          )}
                          <span
                            style={{
                              color: child.isLit ? (isDark ? cPal.core : cPal.deep) : "var(--ink-muted)",
                            }}
                          >
                            {Math.round(child.points)}
                          </span>
                        </span>
                      </button>
                      {hasKids && onDrillDown && (
                        <button
                          type="button"
                          aria-label={`Drill into ${child.name}`}
                          title={`Explore ${child.name} subtree`}
                          onClick={() => onDrillDown(child.id)}
                          className="inline-flex h-6 w-6 shrink-0 cursor-pointer items-center justify-center rounded-md border bg-transparent p-0 transition-colors hover:bg-white/5"
                          style={{
                            borderColor: "var(--border-subtle)",
                            color: "var(--ink-secondary)",
                            minHeight: "1.5rem",
                          }}
                        >
                          <ChevronRight className="h-3.5 w-3.5" aria-hidden="true" />
                        </button>
                      )}
                    </li>
                  );
                })}
              </ul>
            )}

            {directChildren.length > filteredChildren.length && !childFilter.trim() && (
              <p className="mt-1.5 mb-0 text-[11px]" style={{ color: "var(--ink-muted)" }}>
                Showing top {filteredChildren.length} of {directChildren.length}. Use filter or Explore
                subtree.
              </p>
            )}
          </section>
        )}

        {/* Nodes from other categories whose second home is here */}
        {node.linked.length > 0 && (
          <section aria-label="Linked from other categories">
            <div
              className="mb-2 text-[11px] font-medium tracking-wide uppercase"
              style={{ color: "var(--ink-muted)" }}
            >
              Linked here
            </div>
            <ul className="m-0 list-none space-y-1.5 p-0">
              {node.linked.map((entry) => {
                const other = index.byTagId.get(entry.tagId);
                if (!other) return null;
                const otherPalette = domainPalette(entry.category);
                return (
                  <li key={entry.tagId}>
                    <button
                      type="button"
                      onClick={() => onSelectNodeId?.(other.id)}
                      className="flex w-full cursor-pointer items-center justify-between gap-2 rounded-xl border px-2.5 py-1.5 text-left text-xs"
                      style={{
                        background: surfaceCard,
                        borderColor: "var(--border-subtle)",
                        color: "var(--ink-primary)",
                      }}
                    >
                      <span className="flex min-w-0 items-center gap-2">
                        <span
                          className="h-2 w-2 shrink-0 rounded-full"
                          style={{ border: `1.5px dashed ${otherPalette.base}` }}
                        />
                        <span className="truncate font-medium">{other.name}</span>
                        <span className="shrink-0 text-[11px]" style={{ color: "var(--ink-muted)" }}>
                          from {otherPalette.label}
                        </span>
                      </span>
                      <span className="shrink-0 font-mono text-[11px] tabular-nums">
                        {Math.round(entry.points)}
                      </span>
                    </button>
                  </li>
                );
              })}
            </ul>
            <p className="mt-1.5 mb-0 text-[11px]" style={{ color: "var(--ink-muted)" }}>
              Already counted in the points above.
            </p>
          </section>
        )}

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
              style={{ color: "var(--ink-muted)" }}
            >
              <span>Active Tasks</span>
              <span className="font-mono tabular-nums">{detail.active_tasks.length}</span>
            </div>

            {detail.active_tasks.length === 0 ? (
              <p
                className="m-0 rounded-xl border px-3.5 py-3 text-xs"
                style={{ borderColor: "var(--border-subtle)", color: "var(--ink-secondary)" }}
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
                      style={{ background: surfaceCard, borderColor: "var(--border-subtle)" }}
                    >
                      <div className="min-w-0 flex-1">
                        <div className="truncate text-sm font-medium">{task.title}</div>
                        <div
                          className="mt-0.5 flex flex-wrap items-center gap-2 text-[11px]"
                          style={{ color: "var(--ink-secondary)" }}
                        >
                          <span className="capitalize">{task.kind}</span>
                          {task.progress && (
                            <span className="font-mono tabular-nums">
                              {task.progress.done}/{task.progress.target}
                            </span>
                          )}
                          {task.due_date && <span>Due {task.due_date}</span>}
                        </div>
                        {onTaskChanged && (
                          <div className="mt-1">
                            <SecondHomeSwitch conn={conn} task={task} onChanged={secondHomeChanged} />
                          </div>
                        )}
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
              style={{ color: "var(--ink-muted)" }}
            >
              <span>Recent Check-Ins</span>
              <span className="font-mono tabular-nums">{detail.recent_completions.length}</span>
            </div>

            {detail.recent_completions.length === 0 ? (
              <p
                className="m-0 rounded-xl border px-3.5 py-3 text-xs"
                style={{ borderColor: "var(--border-subtle)", color: "var(--ink-secondary)" }}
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
                      style={{ background: surfaceCard, borderColor: "var(--border-subtle)" }}
                    >
                      <div className="flex items-start justify-between gap-2">
                        <div className="min-w-0 flex-1 text-sm font-medium">{comp.task_title}</div>
                        <span
                          className="shrink-0 font-mono text-xs font-semibold tabular-nums"
                          style={{ color: isDark ? palette.core : palette.deep }}
                        >
                          +{Math.round(comp.points)}
                        </span>
                      </div>

                      <div
                        className="mt-1 flex flex-wrap items-center gap-1.5 text-[11px]"
                        style={{ color: "var(--ink-secondary)" }}
                      >
                        <span>{formatCompletionDate(comp.completed_at)}</span>
                        <span
                          className="inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[10px] font-medium"
                          style={{
                            borderColor: `${creditColor}55`,
                            color: isDark ? creditColor : "var(--ink-primary)",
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
                            style={{ borderColor: "var(--border-subtle)", color: "var(--ink-secondary)" }}
                          >
                            via {comp.connection_name}
                          </span>
                        )}
                      </div>

                      {comp.notes && (
                        <p
                          className="mt-1.5 mb-0 text-xs whitespace-pre-wrap"
                          style={{ color: "var(--ink-secondary)" }}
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
            style={{ borderColor: "var(--border-subtle)", color: "var(--ink-secondary)" }}
          >
            The Atma Heart reflects the living sum of every practice across your canopy. Select any domain
            bough or double-click a branch to drill into its subtree.
          </p>
        )}
      </div>
    </aside>
  );
}
