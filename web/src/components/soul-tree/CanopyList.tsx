import { ChevronDown, ChevronRight, FolderTree, Link2, Sparkles } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { domainPalette } from "../../theme/domains";
import {
  type CatalogNode,
  formatCompactCount,
  formatRecency,
  isWithinSubtree,
  type LinkedEntry,
  type SoulTreeIndex,
  searchSoulTreeIndex,
} from "./treeIndex";
import type { TreeMode } from "./treeLayout";

export interface CanopyListProps {
  index: SoulTreeIndex;
  focusRootId: string;
  mode: TreeMode;
  theme: "dark" | "light";
  searchQuery: string;
  selectedNodeId: string | null;
  onSelectNode: (node: CatalogNode) => void;
  onDrillDown?: (nodeId: string) => void;
  dharmaDocked?: boolean;
}

interface VisibleRow {
  node: CatalogNode;
  level: number;
  hasChildren: boolean;
  isExpanded: boolean;
  isSearchResult?: boolean;
  /** Set on a node shown under its second home, with its share there. */
  linked?: LinkedEntry;
}

const ROW_HEIGHT = 54;
const OVERSCAN = 8;
const FALLBACK_RENDER_LIMIT = 120;

function HighlightMatch({ text, query, highlightBg }: { text: string; query: string; highlightBg: string }) {
  const q = query.trim();
  if (!q) return <>{text}</>;
  const idx = text.toLowerCase().indexOf(q.toLowerCase());
  if (idx === -1) return <>{text}</>;
  return (
    <>
      {text.slice(0, idx)}
      <mark className="rounded px-0.5 text-inherit" style={{ background: highlightBg }}>
        {text.slice(idx, idx + q.length)}
      </mark>
      {text.slice(idx + q.length)}
    </>
  );
}

/** Whether opening a row shows anything: its own branches, or nodes linked from other categories. */
function hasRowsBelow(node: CatalogNode): boolean {
  return node.childIds.length > 0 || node.linked.length > 0;
}

function sortChildren(nodes: CatalogNode[]): CatalogNode[] {
  return [...nodes].sort((a, b) => {
    if (b.points !== a.points) return b.points - a.points;
    if (b.activeTasks !== a.activeTasks) return b.activeTasks - a.activeTasks;
    if (b.descendantCount !== a.descendantCount) return b.descendantCount - a.descendantCount;
    return a.name.localeCompare(b.name);
  });
}

export function CanopyList({
  index,
  focusRootId,
  mode,
  theme,
  searchQuery,
  selectedNodeId,
  onSelectNode,
  onDrillDown,
  dharmaDocked = false,
}: CanopyListProps) {
  const isDark = theme === "dark";
  const normalizedQuery = searchQuery.trim().toLowerCase();
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const [scrollTop, setScrollTop] = useState(0);
  const [viewportHeight, setViewportHeight] = useState(0);
  const [litOnly, setLitOnly] = useState(false);

  const focusNode = index.byId.get(focusRootId) ?? index.byId.get("root");

  // Expand immediate children of the current focus root by default so the canopy opens immediately.
  const [expanded, setExpanded] = useState<Set<string>>(() => {
    const initial = new Set<string>();
    if (focusNode) {
      for (const cid of focusNode.childIds) initial.add(cid);
    }
    return initial;
  });

  // Reset scroll and open first tier whenever focusRootId changes.
  useEffect(() => {
    const next = new Set<string>();
    const root = index.byId.get(focusRootId) ?? index.byId.get("root");
    if (root && root.childIds.length <= 16) {
      for (const cid of root.childIds) next.add(cid);
    }
    setExpanded(next);
    setScrollTop(0);
    if (scrollRef.current) scrollRef.current.scrollTop = 0;
  }, [focusRootId, index]);

  // Measure scroll viewport height for windowed virtualization (10,000+ rows -> ~25 DOM nodes).
  useEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    const measure = () => setViewportHeight(el.clientHeight);
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const toggleExpand = useCallback((id: string) => {
    setExpanded((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }, []);

  const handleExpandOneLevel = useCallback(() => {
    const root = index.byId.get(focusRootId) ?? index.byId.get("root");
    if (!root) return;
    setExpanded((prev) => {
      const next = new Set(prev);
      const toAdd: string[] = [];
      for (const cid of root.childIds) {
        const child = index.byId.get(cid);
        if (!child || !hasRowsBelow(child)) continue;
        if (!prev.has(cid)) {
          toAdd.push(cid);
        } else {
          for (const gcid of child.childIds) {
            const grand = index.byId.get(gcid);
            if (grand && hasRowsBelow(grand)) toAdd.push(gcid);
          }
        }
      }
      for (const id of toAdd) next.add(id);
      return next;
    });
  }, [focusRootId, index]);

  const handleCollapseAll = useCallback(() => {
    setExpanded(new Set());
  }, []);

  // Build flat visible row array (only walks expanded branches — O(visible), never mounts 10k DOM nodes).
  const visibleRows = useMemo<VisibleRow[]>(() => {
    if (!focusNode) return [];

    if (normalizedQuery) {
      const rawMatches = searchSoulTreeIndex(index, normalizedQuery, {
        limit: 200,
        scopeRootId: focusRootId,
      });
      const scopedMatches =
        focusRootId === "root"
          ? rawMatches
          : rawMatches.filter((n) => n.id !== focusRootId && isWithinSubtree(n, focusRootId));
      const filtered = litOnly ? scopedMatches.filter((n) => n.isLit || n.activeTasks > 0) : scopedMatches;
      return filtered.map((node) => ({
        node,
        level: 1,
        hasChildren: node.childIds.length > 0,
        isExpanded: false,
        isSearchResult: true,
      }));
    }

    const rows: VisibleRow[] = [];
    const livingFilter = mode === "living";

    const getVisibleChildren = (parent: CatalogNode, level: number): CatalogNode[] => {
      const kids: CatalogNode[] = [];
      for (const cid of parent.childIds) {
        const child = index.byId.get(cid);
        if (!child) continue;
        if (litOnly && !child.subtreeActive) continue;
        kids.push(child);
      }
      const sorted = sortChildren(kids);
      if (!livingFilter || level === 1) return sorted;

      // In living mode below tier 1, keep active branches plus up to 3 frontier buds.
      const active = sorted.filter((c) => c.subtreeActive);
      const dormant = sorted.filter((c) => !c.subtreeActive).slice(0, 3);
      return [...active, ...dormant];
    };

    const getLinked = (parent: CatalogNode) =>
      parent.linked.filter(
        (e) => index.byTagId.has(e.tagId) && (!litOnly || e.points > 0 || e.activeTasks > 0),
      );

    const walk = (parent: CatalogNode, level: number) => {
      const kids = getVisibleChildren(parent, level);
      for (const child of kids) {
        const childVisibleKids = getVisibleChildren(child, level + 1);
        const hasChildren = childVisibleKids.length > 0 || getLinked(child).length > 0;
        const isExpanded = hasChildren && expanded.has(child.id);
        rows.push({
          node: child,
          level,
          hasChildren,
          isExpanded,
        });
        if (isExpanded) {
          walk(child, level + 1);
        }
      }
      // Nodes whose second home is here come last: the same node, not a copy.
      for (const linked of getLinked(parent)) {
        const node = index.byTagId.get(linked.tagId);
        if (node) rows.push({ node, level, hasChildren: false, isExpanded: false, linked });
      }
    };

    walk(focusNode, 1);
    return rows;
  }, [expanded, focusNode, focusRootId, index, litOnly, mode, normalizedQuery]);

  // Compute virtualized slice window.
  const totalRows = visibleRows.length;
  const isVirtualized = viewportHeight > 0 && totalRows > 40;
  const startIndex = isVirtualized ? Math.max(0, Math.floor(scrollTop / ROW_HEIGHT) - OVERSCAN) : 0;
  const endIndex = isVirtualized
    ? Math.min(totalRows, Math.ceil((scrollTop + viewportHeight) / ROW_HEIGHT) + OVERSCAN)
    : Math.min(totalRows, FALLBACK_RENDER_LIMIT);

  const slicedRows = visibleRows.slice(startIndex, endIndex);
  const topPad = isVirtualized ? startIndex * ROW_HEIGHT : 0;
  const bottomPad = isVirtualized ? Math.max(0, (totalRows - endIndex) * ROW_HEIGHT) : 0;

  const scopeTotalCount = focusNode ? focusNode.descendantCount : index.totalCatalogNodes - 1;
  const highlightBg = isDark ? "rgba(200, 250, 132, 0.24)" : "rgba(63, 109, 19, 0.2)";

  return (
    <div
      ref={scrollRef}
      onScroll={(e) => setScrollTop(e.currentTarget.scrollTop)}
      className="h-full w-full overflow-y-auto px-4 pt-40 pb-24 sm:px-6 md:pt-36"
      style={{
        paddingRight: dharmaDocked ? "min(25rem, 40vw)" : undefined,
        background: "var(--bg-radial)",
        color: "var(--ink-primary)",
      }}
    >
      <div className="mx-auto max-w-3xl">
        {/* Toolbar */}
        <div
          className="mb-3 flex flex-wrap items-center justify-between gap-2 text-xs"
          style={{ color: "var(--ink-secondary)" }}
        >
          <span className="font-mono tabular-nums">
            {normalizedQuery
              ? `${totalRows} match${totalRows === 1 ? "" : "es"} for “${searchQuery.trim()}”`
              : `${totalRows} visible · ${formatCompactCount(scopeTotalCount)} in ${
                  focusNode && focusNode.id !== "root" ? focusNode.name : "catalog"
                }`}
          </span>

          <div className="flex flex-wrap items-center gap-1.5">
            <button
              type="button"
              aria-pressed={litOnly}
              onClick={() => setLitOnly((v) => !v)}
              className="cursor-pointer rounded-md border px-2.5 py-1 text-[11px] font-medium transition-colors"
              style={{
                background: litOnly ? "var(--surface-active)" : "var(--surface-1)",
                borderColor: litOnly ? "var(--lime)" : "var(--border-subtle)",
                color: litOnly ? "var(--lime)" : "var(--ink-secondary)",
              }}
            >
              Active only
            </button>
            {!normalizedQuery && (
              <>
                <button
                  type="button"
                  onClick={handleExpandOneLevel}
                  className="cursor-pointer rounded-md border px-2.5 py-1 text-[11px] font-medium transition-colors hover:opacity-90"
                  style={{
                    background: "var(--surface-1)",
                    borderColor: "var(--border-subtle)",
                    color: "var(--ink-secondary)",
                  }}
                >
                  Expand tier
                </button>
                {expanded.size > 0 && (
                  <button
                    type="button"
                    onClick={handleCollapseAll}
                    className="cursor-pointer rounded-md border px-2.5 py-1 text-[11px] font-medium transition-colors hover:opacity-90"
                    style={{
                      background: "var(--surface-1)",
                      borderColor: "var(--border-subtle)",
                      color: "var(--ink-secondary)",
                    }}
                  >
                    Collapse all
                  </button>
                )}
              </>
            )}
          </div>
        </div>

        {visibleRows.length === 0 ? (
          <div
            className="rounded-xl border px-6 py-10 text-center text-sm"
            style={{
              background: "var(--surface-1)",
              borderColor: "var(--border-subtle)",
              color: "var(--ink-secondary)",
            }}
          >
            {normalizedQuery
              ? `No Soul Tree branches match “${searchQuery.trim()}”.`
              : litOnly
                ? "No active branches in this scope yet."
                : "No branches in this scope."}
          </div>
        ) : (
          <ul
            aria-label="Soul Tree canopy list"
            className="m-0 list-none p-0"
            style={{
              paddingTop: `${topPad}px`,
              paddingBottom: `${bottomPad}px`,
            }}
          >
            {slicedRows.map((row) => {
              const { node, level, hasChildren, isExpanded, isSearchResult, linked } = row;
              const isSelected = node.id === selectedNodeId;
              const palette = domainPalette(node.category);
              const creditSum = node.verifiedPoints + node.selfVerifiedPoints + node.unverifiedPoints;
              const verifiedRatio =
                creditSum > 0 ? (node.verifiedPoints + node.selfVerifiedPoints) / creditSum : 0;
              const recency = formatRecency(linked ? linked.lastCompletedAt : node.lastCompletedAt, "short");
              const isLit = linked ? linked.points > 0 : node.isLit;
              const shownPoints = linked ? linked.points : node.points;
              const indentRem = Math.min(6, (level - 1) * 1.1);

              return (
                <li
                  key={linked ? `linked:${node.id}` : node.id}
                  className="pb-1.5"
                  style={{ minHeight: `${ROW_HEIGHT}px` }}
                >
                  <div
                    className="group flex items-center gap-2 rounded-xl border px-3 py-2 transition-colors"
                    style={{
                      marginLeft: `${indentRem}rem`,
                      background: isSelected
                        ? isDark
                          ? `${palette.base}20`
                          : `${palette.base}1c`
                        : "var(--surface-1)",
                      borderColor: isSelected ? palette.base : "var(--border-subtle)",
                    }}
                  >
                    {!isSearchResult &&
                      (hasChildren ? (
                        <button
                          type="button"
                          aria-label={`${isExpanded ? "Collapse" : "Expand"} ${node.name}`}
                          aria-expanded={isExpanded}
                          onClick={() => toggleExpand(node.id)}
                          className="inline-flex h-6 w-6 shrink-0 cursor-pointer items-center justify-center rounded-md border-0 bg-transparent p-0"
                          style={{ color: "var(--ink-secondary)", minHeight: "1.5rem" }}
                        >
                          {isExpanded ? (
                            <ChevronDown className="h-4 w-4" aria-hidden="true" />
                          ) : (
                            <ChevronRight className="h-4 w-4" aria-hidden="true" />
                          )}
                        </button>
                      ) : (
                        <span className="inline-block h-6 w-6 shrink-0" aria-hidden="true" />
                      ))}

                    <button
                      type="button"
                      aria-current={isSelected ? "true" : undefined}
                      onClick={() => onSelectNode(node)}
                      className="flex min-w-0 flex-1 cursor-pointer items-center justify-between gap-3 border-0 bg-transparent p-0 text-left"
                      style={{ color: "var(--ink-primary)", minHeight: "1.9rem" }}
                    >
                      <div className="min-w-0 flex-1">
                        <div className="flex min-w-0 items-center gap-2">
                          <span
                            className="inline-flex h-2.5 w-2.5 shrink-0 items-center justify-center rounded-full"
                            style={{
                              backgroundColor: node.isLit && !linked ? palette.base : "transparent",
                              border: linked
                                ? `1.5px dashed ${palette.base}`
                                : node.isLit
                                  ? `1px solid ${palette.core}`
                                  : `1.5px solid ${palette.base}88`,
                              boxShadow:
                                node.isLit && !linked && isDark ? `0 0 8px ${palette.base}88` : "none",
                              opacity: node.isLit || node.activeTasks > 0 ? 1 : 0.48,
                            }}
                          />

                          <span
                            className={`truncate ${
                              level === 1 && !isSearchResult
                                ? "text-[15px] font-semibold"
                                : "text-sm font-medium"
                            }`}
                            style={{
                              fontFamily: 'var(--font-sans, "Space Grotesk Variable", sans-serif)',
                              opacity: node.isLit || node.activeTasks > 0 || level === 1 ? 1 : 0.78,
                            }}
                          >
                            <HighlightMatch text={node.name} query={searchQuery} highlightBg={highlightBg} />
                          </span>

                          {linked && (
                            <span
                              className="inline-flex shrink-0 items-center gap-1 text-[11px]"
                              style={{ color: "var(--ink-muted)" }}
                            >
                              <Link2 className="h-3.5 w-3.5" aria-hidden="true" />
                              linked from {palette.label}
                            </span>
                          )}

                          {!linked && node.hasVerified && (
                            <span
                              title="Contains Dokim-verified points"
                              className="inline-flex shrink-0 items-center"
                              style={{ color: isDark ? palette.core : palette.deep }}
                            >
                              <Sparkles className="h-3.5 w-3.5" aria-hidden="true" />
                            </span>
                          )}

                          {!linked && node.descendantCount > 0 && (
                            <span
                              className="shrink-0 font-mono text-[10px] tabular-nums"
                              style={{ color: "var(--ink-muted)" }}
                            >
                              {formatCompactCount(node.descendantCount)}
                            </span>
                          )}

                          {!linked && !isExpanded && node.linked.length > 0 && (
                            <span
                              className="inline-flex shrink-0 items-center gap-1 text-[11px]"
                              style={{ color: "var(--ink-muted)" }}
                            >
                              <Link2 className="h-3.5 w-3.5" aria-hidden="true" />
                              {node.linked.length} linked
                            </span>
                          )}

                          {!linked && node.activeTasks > 0 && (
                            <span
                              className="shrink-0 rounded-full border px-1.5 py-0.5 text-[10px]"
                              style={{ borderColor: "var(--border-subtle)", color: "var(--ink-secondary)" }}
                            >
                              {node.activeTasks} active
                            </span>
                          )}
                        </div>

                        {isSearchResult && node.pathSegments.length > 1 && (
                          <div
                            className="mt-0.5 truncate pl-4 text-[11px]"
                            style={{ color: "var(--ink-muted)" }}
                          >
                            {node.pathSegments.slice(0, -1).join(" › ")}
                          </div>
                        )}
                      </div>

                      <div className="flex shrink-0 items-center gap-3">
                        {recency && (
                          <span className="hidden text-xs sm:inline" style={{ color: "var(--ink-muted)" }}>
                            {recency}
                          </span>
                        )}

                        {!linked && creditSum > 0 && (
                          <span
                            className="hidden h-1.5 w-12 overflow-hidden rounded-full sm:inline-flex"
                            style={{
                              background: isDark ? "rgba(214,232,224,0.12)" : "rgba(22,36,28,0.12)",
                            }}
                            title={`${Math.round(node.verifiedPoints + node.selfVerifiedPoints)} trusted / ${Math.round(node.unverifiedPoints)} unverified`}
                          >
                            <span
                              style={{ width: `${verifiedRatio * 100}%`, backgroundColor: palette.base }}
                            />
                          </span>
                        )}

                        <span
                          className="min-w-[3.5rem] text-right font-mono text-xs font-semibold tabular-nums"
                          style={{
                            color: isLit ? (isDark ? palette.core : palette.deep) : "var(--ink-muted)",
                          }}
                        >
                          {Math.round(shownPoints)} pts
                        </span>
                      </div>
                    </button>

                    {!linked && node.childIds.length > 0 && onDrillDown && (
                      <button
                        type="button"
                        aria-label={`Drill into ${node.name}`}
                        title={`Focus ${node.name} subtree`}
                        onClick={() => onDrillDown(node.id)}
                        className="inline-flex h-7 w-7 shrink-0 cursor-pointer items-center justify-center rounded-md border bg-transparent p-0 transition-colors hover:border-[var(--lime)] hover:text-[var(--lime)]"
                        style={{
                          borderColor: "var(--border-subtle)",
                          color: "var(--ink-muted)",
                          minHeight: "1.75rem",
                        }}
                      >
                        <FolderTree className="h-3.5 w-3.5" aria-hidden="true" />
                      </button>
                    )}
                  </div>
                </li>
              );
            })}
          </ul>
        )}
      </div>
    </div>
  );
}
