import {
  ArrowUpLeft,
  ChevronDown,
  ChevronRight,
  FolderTree,
  HelpCircle,
  List,
  Maximize2,
  Minus,
  Plus,
  Search,
  Sparkles,
  Trees,
  X,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { Connection, CreditFilter, SkillTree, Task } from "../api/client";
import { CanopyList } from "../components/soul-tree/CanopyList";
import { NodeInspector } from "../components/soul-tree/NodeInspector";
import { TreeCanvas, type TreeCanvasHandle } from "../components/soul-tree/TreeCanvas";
import {
  buildSoulTreeIndex,
  type CatalogNode,
  formatCompactCount,
  getAncestryTrail,
  getSiblings,
  linkedNodeIds,
  searchSoulTreeIndex,
} from "../components/soul-tree/treeIndex";
import {
  buildSoulTreeLayout,
  PROGRESSIVE_CANOPY_BUDGET,
  type TreeMode,
} from "../components/soul-tree/treeLayout";
import { CREDIT_OPTIONS } from "../tasks";
import { computeAtmaAura, domainPalette } from "../theme/domains";

export interface SoulTreePulse {
  id: number;
  tagIds: number[];
  category?: string | null;
}

export interface SoulTreeProps {
  conn: Connection;
  skillTree: SkillTree | null;
  credit: CreditFilter;
  onCreditChange: (credit: CreditFilter) => void;
  theme: "dark" | "light";
  canCheckIn: boolean;
  canManage: boolean;
  onCompleteTask: (task: Task) => void;
  onTaskChanged?: (task: Task) => void;
  onAddTask: () => void;
  pulseSignal?: SoulTreePulse | null;
  dharmaDocked?: boolean;
  jumpToNodeId?: string | null;
  onJumpConsumed?: () => void;
}

export function SoulTree({
  conn,
  skillTree,
  credit,
  onCreditChange,
  theme,
  canCheckIn,
  canManage,
  onCompleteTask,
  onTaskChanged,
  onAddTask,
  pulseSignal,
  dharmaDocked = false,
  jumpToNodeId,
  onJumpConsumed,
}: SoulTreeProps) {
  const canvasRef = useRef<TreeCanvasHandle | null>(null);
  const pendingZoomIdRef = useRef<string | null>(null);
  const blurTimerRef = useRef<number | null>(null);

  const [mode, setMode] = useState<TreeMode>("living");
  const [view, setView] = useState<"tree" | "list">("tree");
  const [focusRootId, setFocusRootId] = useState<string>("root");
  const [unboundedCanopy, setUnboundedCanopy] = useState(false);
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);
  const [searchQuery, setSearchQuery] = useState("");
  const [searchFocused, setSearchFocused] = useState(false);
  const [legendOpen, setLegendOpen] = useState(false);
  const [siblingMenuOpen, setSiblingMenuOpen] = useState(false);

  const isDark = theme === "dark";
  const aura = useMemo(() => computeAtmaAura(skillTree), [skillTree]);

  // Build flat catalog index ONCE per SkillTree update (shared across layout, search, list, inspector).
  const catalogIndex = useMemo(() => (skillTree ? buildSoulTreeIndex(skillTree) : null), [skillTree]);

  // If the tree swaps and focusRootId no longer exists, fall back cleanly to global root.
  const activeFocusId = useMemo(() => {
    if (!catalogIndex) return "root";
    return catalogIndex.byId.has(focusRootId) ? focusRootId : "root";
  }, [catalogIndex, focusRootId]);

  const layout = useMemo(() => {
    if (!skillTree || !catalogIndex) return null;
    const maxVisibleNodes =
      mode === "full" && !unboundedCanopy ? PROGRESSIVE_CANOPY_BUDGET : Number.POSITIVE_INFINITY;
    return buildSoulTreeLayout(skillTree, mode, undefined, {
      index: catalogIndex,
      focusRootId: activeFocusId,
      maxVisibleNodes,
    });
  }, [activeFocusId, catalogIndex, mode, skillTree, unboundedCanopy]);

  // Pre-indexed sub-millisecond search across all 10,000+ catalog nodes (zero layout rebuild!).
  const searchPool = useMemo<CatalogNode[]>(() => {
    if (!catalogIndex) return [];
    return searchSoulTreeIndex(catalogIndex, searchQuery, {
      limit: 10,
      scopeRootId: activeFocusId,
    });
  }, [activeFocusId, catalogIndex, searchQuery]);

  // Top-level L1 domains for 1-click drill-down chips when at global root.
  const l1Domains = useMemo<CatalogNode[]>(() => {
    if (!catalogIndex) return [];
    const root = catalogIndex.byId.get("root");
    if (!root) return [];
    return root.childIds.map((id) => catalogIndex.byId.get(id)).filter((n): n is CatalogNode => Boolean(n));
  }, [catalogIndex]);

  // Breadcrumb trail & lateral sibling switcher for the active drilled-down scope.
  const focusTrail = useMemo<CatalogNode[]>(() => {
    if (!catalogIndex) return [];
    return getAncestryTrail(catalogIndex, activeFocusId);
  }, [activeFocusId, catalogIndex]);

  const focusSiblings = useMemo<CatalogNode[]>(() => {
    if (!catalogIndex || activeFocusId === "root") return [];
    return getSiblings(catalogIndex, activeFocusId);
  }, [activeFocusId, catalogIndex]);

  // Cleanup pending search blur timer on unmount.
  useEffect(() => {
    return () => {
      if (blurTimerRef.current !== null) window.clearTimeout(blurTimerRef.current);
    };
  }, []);

  // Execute queued camera jump after scope/mode updates bring the node into the active layout.
  useEffect(() => {
    const queuedId = pendingZoomIdRef.current;
    if (!queuedId || !layout) return;
    if (layout.byId.has(queuedId)) {
      pendingZoomIdRef.current = null;
      canvasRef.current?.zoomToNode(queuedId);
    }
  }, [layout]);

  const navigateToCatalogNode = useCallback(
    (nodeId: string) => {
      if (!catalogIndex) return;
      const target = catalogIndex.byId.get(nodeId);
      setSelectedNodeId(nodeId);
      setSiblingMenuOpen(false);
      if (view !== "tree" || !target) return;

      if (layout?.byId.has(nodeId)) {
        canvasRef.current?.zoomToNode(nodeId);
        return;
      }

      // Bring hidden/deep/out-of-scope node into view cleanly by focusing its parent branch.
      pendingZoomIdRef.current = nodeId;
      const desiredFocus = target.depth <= 1 ? "root" : (target.parentId ?? "root");
      if (desiredFocus !== activeFocusId) {
        setFocusRootId(desiredFocus);
        setUnboundedCanopy(false);
      }
      if (!target.subtreeActive && mode === "living") {
        setMode("full");
      }
    },
    [activeFocusId, catalogIndex, layout, mode, view],
  );

  // Support external jump requests from the ⌘K Command Palette.
  useEffect(() => {
    if (!jumpToNodeId || !catalogIndex) return;
    navigateToCatalogNode(jumpToNodeId);
    onJumpConsumed?.();
  }, [catalogIndex, jumpToNodeId, navigateToCatalogNode, onJumpConsumed]);

  const handleDrillDown = useCallback(
    (nodeId: string) => {
      if (!catalogIndex) return;
      const target = catalogIndex.byId.get(nodeId);
      if (!target || target.childIds.length === 0) return;
      setFocusRootId(nodeId);
      setUnboundedCanopy(false);
      setSiblingMenuOpen(false);
      // When drilling into a dormant branch from Living mode, switch to Full so its children bloom!
      if (!target.subtreeActive && mode === "living") {
        setMode("full");
      }
    },
    [catalogIndex, mode],
  );

  const handleStepUp = useCallback(() => {
    if (!catalogIndex || activeFocusId === "root") return;
    const current = catalogIndex.byId.get(activeFocusId);
    const parentId = current?.parentId ?? "root";
    setFocusRootId(parentId);
    setUnboundedCanopy(false);
    setSiblingMenuOpen(false);
  }, [activeFocusId, catalogIndex]);

  // Keyboard shortcut: Alt+ArrowUp steps up one level when drilled into a subtree.
  useEffect(() => {
    if (activeFocusId === "root") return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.altKey && e.key === "ArrowUp") {
        e.preventDefault();
        handleStepUp();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [activeFocusId, handleStepUp]);

  // Lookup selected node in full catalogIndex so switching modes/scopes never drops NodeInspector.
  const selectedNode = useMemo<CatalogNode | null>(() => {
    if (!selectedNodeId || !catalogIndex) return null;
    return catalogIndex.byId.get(selectedNodeId) ?? null;
  }, [catalogIndex, selectedNodeId]);

  // The selected node's links across categories, each drawn to the nearest branch in view.
  const homeLinkIds = useMemo(() => {
    if (!catalogIndex || !layout) return [];
    const seen = linkedNodeIds(catalogIndex, selectedNodeId).flatMap((id) => {
      const trail = [id, ...(catalogIndex.byId.get(id)?.ancestorIds ?? [])];
      const shown = trail.find((other) => layout.byId.has(other));
      return shown && shown !== "root" && shown !== selectedNodeId ? [shown] : [];
    });
    return Array.from(new Set(seen));
  }, [catalogIndex, layout, selectedNodeId]);

  const handleSelectNode = useCallback((node: { id: string } | null) => {
    setSelectedNodeId(node ? node.id : null);
  }, []);

  const handlePickSearchResult = useCallback(
    (node: CatalogNode) => {
      setSearchFocused(false);
      setSearchQuery("");
      navigateToCatalogNode(node.id);
    },
    [navigateToCatalogNode],
  );

  const isDormantEmpty = Boolean(skillTree && skillTree.points === 0 && skillTree.active_tasks === 0);
  const isScoped = activeFocusId !== "root";

  return (
    <section
      aria-label="Soul Tree"
      className="relative h-full min-h-[calc(100dvh-70px)] w-full overflow-hidden"
      style={{
        background: "var(--bg-canvas)",
        color: "var(--ink-primary)",
      }}
    >
      {/* Main Tree Canvas or Virtualized Canopy List */}
      {!layout || !catalogIndex ? (
        <div className="flex h-full min-h-[calc(100dvh-70px)] flex-col items-center justify-center gap-3 px-6 text-center">
          <div
            className="h-12 w-12 animate-pulse rounded-full"
            style={{
              background: aura.orbCss,
              boxShadow: `0 0 28px ${aura.primaryColor}55`,
            }}
          />
          <p
            className="m-0 text-base font-medium tracking-tight"
            style={{
              fontFamily: 'var(--font-display, "Space Grotesk Variable", sans-serif)',
              color: "var(--ink-secondary)",
            }}
          >
            Awakening your Soul Tree…
          </p>
        </div>
      ) : view === "tree" ? (
        <div className="h-full min-h-[calc(100dvh-70px)] w-full">
          <TreeCanvas
            ref={canvasRef}
            layout={layout}
            aura={aura}
            theme={theme}
            selectedNodeId={selectedNodeId}
            homeLinkIds={homeLinkIds}
            onSelectNode={handleSelectNode}
            onDrillDown={handleDrillDown}
            onStepUp={handleStepUp}
            pulseSignal={pulseSignal}
            dharmaDocked={dharmaDocked}
            inspectorOpen={Boolean(selectedNode)}
          />
        </div>
      ) : (
        <div className="h-full min-h-[calc(100dvh-70px)] w-full">
          <CanopyList
            index={catalogIndex}
            focusRootId={activeFocusId}
            mode={mode}
            theme={theme}
            searchQuery={searchQuery}
            selectedNodeId={selectedNodeId}
            onSelectNode={handleSelectNode}
            onDrillDown={handleDrillDown}
            dharmaDocked={dharmaDocked}
          />
        </div>
      )}

      {/* Floating Top HUD Overlay (pointer-events-none wrapper so canvas pan/zoom works around controls) */}
      <div className="pointer-events-none absolute inset-x-3 top-3 z-20 flex flex-wrap items-start justify-between gap-2.5 sm:inset-x-4 sm:top-4">
        {/* Top-Left Stack: Atma Aura Pill + Subtree Scope Breadcrumbs / Domain Quick-Jump */}
        <div className="flex max-w-[min(28rem,calc(100vw-1.5rem))] flex-col items-start gap-2">
          <div
            className="pointer-events-auto flex w-full max-w-[23rem] flex-col gap-2 rounded-xl border px-3.5 py-2.5 shadow-xl"
            style={{
              background: "var(--surface-glass)",
              borderColor: "var(--border-subtle)",
              backdropFilter: "blur(16px)",
            }}
          >
            <div className="flex items-center gap-3">
              {/* Live Glowing Aura Orb */}
              <div
                aria-hidden="true"
                className="h-9 w-9 shrink-0 rounded-full border"
                style={{
                  background: aura.orbCss,
                  borderColor: isDark ? "rgba(255,255,255,0.22)" : "rgba(22,36,28,0.16)",
                  boxShadow: aura.dormant
                    ? "none"
                    : isDark
                      ? `0 0 18px ${aura.primaryColor}70`
                      : `0 2px 12px ${aura.primaryColor}45`,
                }}
              />

              <div className="min-w-0 flex-1">
                <div className="flex items-baseline justify-between gap-3">
                  <span
                    className="truncate text-sm font-semibold tracking-tight"
                    style={{ fontFamily: 'var(--font-display, "Space Grotesk Variable", sans-serif)' }}
                  >
                    {aura.label}
                  </span>
                  <span
                    className="shrink-0 font-mono text-xs font-semibold tabular-nums"
                    style={{
                      color: aura.dormant
                        ? "var(--ink-secondary)"
                        : isDark
                          ? aura.primaryColor
                          : "var(--ink-primary)",
                    }}
                  >
                    {Math.round(skillTree?.points ?? 0)} pts
                  </span>
                </div>

                {/* Compact Multi-Domain Color Proportion Bar */}
                <div
                  className="mt-1.5 flex h-1.5 w-full overflow-hidden rounded-full"
                  style={{
                    background: isDark ? "rgba(214, 232, 224, 0.08)" : "rgba(22, 36, 28, 0.08)",
                  }}
                  role="img"
                  aria-label="Domain point proportions"
                >
                  {aura.shares.length > 0 ? (
                    aura.shares.map((s) => (
                      <div
                        key={s.palette.key}
                        style={{
                          width: `${Math.max(4, s.share * 100)}%`,
                          backgroundColor: s.palette.base,
                        }}
                        title={`${s.palette.label}: ${Math.round(s.points)} pts (${Math.round(s.share * 100)}%)`}
                      />
                    ))
                  ) : (
                    <div className="w-full opacity-35" style={{ backgroundColor: "#64786e" }} />
                  )}
                </div>
              </div>
            </div>

            {/* Credit Filter Segmented Toggle */}
            <fieldset
              aria-label="Dokim credit filter"
              className="m-0 flex items-center gap-1 rounded-lg border p-0.5"
              style={{
                borderColor: "var(--border-subtle)",
                background: isDark ? "var(--surface-1)" : "rgba(16, 17, 16, 0.04)",
              }}
            >
              {CREDIT_OPTIONS.map((opt) => {
                const active = credit === opt.value;
                return (
                  <button
                    key={opt.value}
                    type="button"
                    aria-pressed={active}
                    onClick={() => onCreditChange(opt.value)}
                    className="flex-1 cursor-pointer rounded-md border-0 px-2.5 py-1 text-xs font-medium transition-colors"
                    style={{
                      background: active ? "var(--surface-active)" : "transparent",
                      color: active ? "var(--lime)" : "var(--ink-secondary)",
                      minHeight: "1.75rem",
                    }}
                  >
                    {opt.label}
                  </button>
                );
              })}
            </fieldset>
          </div>

          {/* Subtree Scope Breadcrumb Bar (when drilled in) OR 1-Click Domain Focus Chips (at root) */}
          {catalogIndex && layout && (
            <nav
              aria-label="Soul Tree scope navigation"
              className="pointer-events-auto relative flex flex-wrap items-center gap-1 rounded-xl border px-2 py-1.5 shadow-lg"
              style={{
                background: "var(--surface-glass)",
                borderColor: isScoped ? "var(--border-hover)" : "var(--border-subtle)",
                backdropFilter: "blur(16px)",
              }}
            >
              {isScoped ? (
                <>
                  <button
                    type="button"
                    aria-label="Step up to parent branch"
                    title="Step up (Alt+Up)"
                    onClick={handleStepUp}
                    className="inline-flex h-6 w-6 shrink-0 cursor-pointer items-center justify-center rounded-md border bg-transparent p-0 transition-colors hover:border-[var(--lime)] hover:text-[var(--lime)]"
                    style={{
                      borderColor: "var(--border-subtle)",
                      color: "var(--ink-secondary)",
                    }}
                  >
                    <ArrowUpLeft className="h-3.5 w-3.5" aria-hidden="true" />
                  </button>

                  {focusTrail.map((crumb, idx) => {
                    const isLast = idx === focusTrail.length - 1;
                    const pal = domainPalette(crumb.category);
                    return (
                      <span key={crumb.id} className="inline-flex items-center gap-1 text-xs">
                        {idx > 0 && (
                          <ChevronRight
                            className="h-3 w-3 shrink-0 opacity-50"
                            style={{ color: "var(--ink-muted)" }}
                            aria-hidden="true"
                          />
                        )}
                        {isLast ? (
                          <div className="relative">
                            <button
                              type="button"
                              aria-expanded={siblingMenuOpen}
                              aria-haspopup="listbox"
                              onClick={() => focusSiblings.length > 1 && setSiblingMenuOpen((open) => !open)}
                              className="inline-flex cursor-pointer items-center gap-1 rounded-md border px-2 py-0.5 text-xs font-semibold transition-colors"
                              style={{
                                background: "var(--surface-active)",
                                borderColor: "var(--border-hover)",
                                color: isDark ? pal.core : pal.deep,
                              }}
                            >
                              <span
                                className="h-1.5 w-1.5 rounded-full"
                                style={{ backgroundColor: pal.base }}
                                aria-hidden="true"
                              />
                              <span className="max-w-[10rem] truncate">{crumb.name}</span>
                              {focusSiblings.length > 1 && (
                                <ChevronDown className="h-3 w-3 opacity-75" aria-hidden="true" />
                              )}
                            </button>

                            {siblingMenuOpen && focusSiblings.length > 1 && (
                              <div
                                role="listbox"
                                aria-label="Switch sibling branch"
                                className="studio-dialog absolute top-full left-0 z-40 mt-1.5 max-h-60 w-56 overflow-y-auto p-1"
                              >
                                <div className="studio-cap px-2 py-1">Sibling branches</div>
                                {focusSiblings.map((sib) => {
                                  const sPal = domainPalette(sib.category);
                                  const isCurrent = sib.id === activeFocusId;
                                  const hasKids = sib.childIds.length > 0;
                                  return (
                                    <button
                                      key={sib.id}
                                      type="button"
                                      role="option"
                                      aria-selected={isCurrent}
                                      onClick={() => {
                                        setSiblingMenuOpen(false);
                                        if (hasKids) {
                                          handleDrillDown(sib.id);
                                        } else {
                                          navigateToCatalogNode(sib.id);
                                        }
                                      }}
                                      className="flex w-full cursor-pointer items-center justify-between gap-2 rounded-md border-0 px-2 py-1.5 text-left text-xs transition-colors hover:bg-white/5"
                                      style={{
                                        background: isCurrent ? "var(--surface-active)" : "transparent",
                                        color: isCurrent ? "var(--lime)" : "var(--ink-primary)",
                                      }}
                                    >
                                      <span className="flex min-w-0 items-center gap-1.5">
                                        <span
                                          className="h-1.5 w-1.5 shrink-0 rounded-full"
                                          style={{ backgroundColor: sPal.base }}
                                        />
                                        <span className="truncate">{sib.name}</span>
                                      </span>
                                      <span
                                        className="shrink-0 font-mono text-[10px] tabular-nums"
                                        style={{ color: "var(--ink-muted)" }}
                                      >
                                        {sib.descendantCount > 0
                                          ? `${formatCompactCount(sib.descendantCount)}`
                                          : `${Math.round(sib.points)}p`}
                                      </span>
                                    </button>
                                  );
                                })}
                              </div>
                            )}
                          </div>
                        ) : (
                          <button
                            type="button"
                            onClick={() => {
                              setFocusRootId(crumb.id);
                              setUnboundedCanopy(false);
                              setSiblingMenuOpen(false);
                            }}
                            className="cursor-pointer rounded border-0 bg-transparent px-1 py-0.5 text-xs font-medium transition-colors hover:underline"
                            style={{ color: "var(--ink-secondary)" }}
                          >
                            {crumb.id === "root" ? "Canopy" : crumb.name}
                          </button>
                        )}
                      </span>
                    );
                  })}

                  <span
                    className="ml-1 font-mono text-[10px] tabular-nums"
                    style={{ color: "var(--ink-muted)" }}
                  >
                    {formatCompactCount(layout.scopeCatalogNodes - 1)} nodes
                  </span>
                </>
              ) : (
                <>
                  <span className="studio-cap px-1.5">Drill in</span>
                  {l1Domains.map((dom) => {
                    const pal = domainPalette(dom.category);
                    const hasKids = dom.childIds.length > 0;
                    return (
                      <button
                        key={dom.id}
                        type="button"
                        onClick={() => (hasKids ? handleDrillDown(dom.id) : setSelectedNodeId(dom.id))}
                        title={
                          hasKids
                            ? `Explore ${dom.name} (${dom.descendantCount} nodes)`
                            : `Inspect ${dom.name}`
                        }
                        className="inline-flex cursor-pointer items-center gap-1.5 rounded-md border px-2 py-0.5 text-[11px] font-medium transition-colors hover:border-[var(--border-hover)]"
                        style={{
                          background: "var(--surface-1)",
                          borderColor: "var(--border-subtle)",
                          color: "var(--ink-primary)",
                        }}
                      >
                        <span
                          className="h-1.5 w-1.5 shrink-0 rounded-full"
                          style={{ backgroundColor: pal.base }}
                          aria-hidden="true"
                        />
                        <span>{dom.name}</span>
                        {dom.descendantCount > 0 && (
                          <span
                            className="font-mono text-[10px] tabular-nums"
                            style={{ color: "var(--ink-muted)" }}
                          >
                            {formatCompactCount(dom.descendantCount)}
                          </span>
                        )}
                      </button>
                    );
                  })}
                </>
              )}
            </nav>
          )}
        </div>

        {/* Top-Right Control Bar */}
        <div
          className="pointer-events-auto flex flex-wrap items-center gap-2 rounded-xl border p-1.5 shadow-xl"
          style={{
            background: "var(--surface-glass)",
            borderColor: "var(--border-subtle)",
            backdropFilter: "blur(16px)",
          }}
        >
          {/* Fast Catalog Search Jump (sub-ms across 10,000+ nodes) */}
          <div className="relative">
            <div
              className="flex items-center gap-1.5 rounded-lg border px-2.5 py-1"
              style={{
                borderColor: searchFocused ? "var(--lime)" : "var(--border-subtle)",
                background: isDark ? "var(--surface-2)" : "rgba(255, 255, 255, 0.85)",
              }}
            >
              <Search className="h-3.5 w-3.5 shrink-0 opacity-65" aria-hidden="true" />
              <input
                type="search"
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                onFocus={() => {
                  if (blurTimerRef.current !== null) window.clearTimeout(blurTimerRef.current);
                  setSearchFocused(true);
                }}
                onBlur={() => {
                  blurTimerRef.current = window.setTimeout(() => setSearchFocused(false), 160);
                }}
                placeholder="Jump to node…"
                aria-label="Search Soul Tree nodes"
                className="m-0 w-32 border-0 bg-transparent p-0 text-xs outline-none sm:w-44"
                style={{ color: "var(--ink-primary)" }}
              />
              {searchQuery && (
                <button
                  type="button"
                  aria-label="Clear search"
                  onClick={() => setSearchQuery("")}
                  className="inline-flex h-4 w-4 cursor-pointer items-center justify-center border-0 bg-transparent p-0"
                  style={{ color: "var(--ink-muted)", minHeight: "1rem" }}
                >
                  <X className="h-3 w-3" aria-hidden="true" />
                </button>
              )}
            </div>

            {searchFocused && searchQuery.trim().length > 0 && view === "tree" && (
              <div
                role="listbox"
                aria-label="Matching Soul Tree nodes"
                className="studio-dialog absolute right-0 z-40 mt-1.5 max-h-72 overflow-y-auto p-1"
                style={{ minWidth: "18rem" }}
              >
                {searchPool.length === 0 ? (
                  <div className="px-3 py-2 text-xs" style={{ color: "var(--ink-muted)" }}>
                    No matching nodes found.
                  </div>
                ) : (
                  searchPool.map((item) => {
                    const pal = domainPalette(item.category);
                    const parentPath =
                      item.pathSegments.length > 1 ? item.pathSegments.slice(0, -1).join(" › ") : pal.label;
                    return (
                      <div key={item.id} className="flex items-center gap-1">
                        <button
                          type="button"
                          role="option"
                          aria-selected={item.id === selectedNodeId}
                          onMouseDown={(e) => {
                            e.preventDefault();
                            handlePickSearchResult(item);
                          }}
                          className="flex min-w-0 flex-1 cursor-pointer items-center justify-between gap-2 rounded-lg border-0 bg-transparent px-2.5 py-2 text-left text-xs transition-colors hover:bg-white/5"
                          style={{ color: "var(--ink-primary)", minHeight: "2.25rem" }}
                        >
                          <span className="flex min-w-0 items-center gap-2">
                            <span
                              className="h-2 w-2 shrink-0 rounded-full"
                              style={{ backgroundColor: pal.base }}
                            />
                            <span className="min-w-0">
                              <span className="block truncate font-medium">{item.name}</span>
                              <span
                                className="block truncate text-[10px]"
                                style={{ color: "var(--ink-muted)" }}
                              >
                                {parentPath}
                              </span>
                            </span>
                          </span>
                          <span className="flex shrink-0 items-center gap-1.5 font-mono text-[11px] tabular-nums">
                            {item.descendantCount > 0 && (
                              <span style={{ color: "var(--ink-muted)" }}>
                                +{formatCompactCount(item.descendantCount)}
                              </span>
                            )}
                            <span
                              style={{
                                color: item.isLit ? (isDark ? pal.core : pal.deep) : "var(--ink-muted)",
                              }}
                            >
                              {Math.round(item.points)}
                            </span>
                          </span>
                        </button>
                        {item.childIds.length > 0 && (
                          <button
                            type="button"
                            aria-label={`Drill into ${item.name}`}
                            title={`Focus ${item.name} subtree`}
                            onMouseDown={(e) => {
                              e.preventDefault();
                              setSearchFocused(false);
                              setSearchQuery("");
                              handleDrillDown(item.id);
                            }}
                            className="inline-flex h-7 w-7 shrink-0 cursor-pointer items-center justify-center rounded-md border bg-transparent p-0 transition-colors hover:border-[var(--lime)] hover:text-[var(--lime)]"
                            style={{
                              borderColor: "var(--border-subtle)",
                              color: "var(--ink-muted)",
                            }}
                          >
                            <FolderTree className="h-3.5 w-3.5" aria-hidden="true" />
                          </button>
                        )}
                      </div>
                    );
                  })
                )}
              </div>
            )}
          </div>

          {/* Living / Full Canopy Toggle */}
          <fieldset
            aria-label="Canopy density"
            className="m-0 flex items-center gap-0.5 rounded-lg border p-0.5"
            style={{
              borderColor: "var(--border-subtle)",
              background: isDark ? "var(--surface-1)" : "rgba(16, 17, 16, 0.04)",
            }}
          >
            <button
              type="button"
              aria-pressed={mode === "living"}
              onClick={() => {
                setMode("living");
                setUnboundedCanopy(false);
              }}
              className="cursor-pointer rounded-md border-0 px-2.5 py-1 text-xs font-medium"
              style={{
                background: mode === "living" ? "var(--surface-active)" : "transparent",
                color: mode === "living" ? "var(--lime)" : "var(--ink-secondary)",
                minHeight: "1.75rem",
              }}
            >
              Living
            </button>
            <button
              type="button"
              aria-pressed={mode === "full"}
              onClick={() => setMode("full")}
              className="cursor-pointer rounded-md border-0 px-2.5 py-1 text-xs font-medium"
              style={{
                background: mode === "full" ? "var(--surface-active)" : "transparent",
                color: mode === "full" ? "var(--lime)" : "var(--ink-secondary)",
                minHeight: "1.75rem",
              }}
            >
              Full
            </button>
          </fieldset>

          {/* Tree / List View Toggle */}
          <fieldset
            aria-label="Display mode"
            className="m-0 flex items-center gap-0.5 rounded-lg border p-0.5"
            style={{
              borderColor: "var(--border-subtle)",
              background: isDark ? "var(--surface-1)" : "rgba(16, 17, 16, 0.04)",
            }}
          >
            <button
              type="button"
              aria-pressed={view === "tree"}
              onClick={() => setView("tree")}
              className="inline-flex cursor-pointer items-center gap-1 rounded-md border-0 px-2.5 py-1 text-xs font-medium"
              style={{
                background: view === "tree" ? "var(--surface-active)" : "transparent",
                color: view === "tree" ? "var(--lime)" : "var(--ink-secondary)",
                minHeight: "1.75rem",
              }}
            >
              <Trees className="h-3.5 w-3.5" aria-hidden="true" />
              Tree
            </button>
            <button
              type="button"
              aria-pressed={view === "list"}
              onClick={() => setView("list")}
              className="inline-flex cursor-pointer items-center gap-1 rounded-md border-0 px-2.5 py-1 text-xs font-medium"
              style={{
                background: view === "list" ? "var(--surface-active)" : "transparent",
                color: view === "list" ? "var(--lime)" : "var(--ink-secondary)",
                minHeight: "1.75rem",
              }}
            >
              <List className="h-3.5 w-3.5" aria-hidden="true" />
              List
            </button>
          </fieldset>
        </div>
      </div>

      {/* Bottom-Left Canvas Zoom, Progressive Canopy Status & Visual Legend Controls */}
      {layout && view === "tree" && (
        <div className="pointer-events-none absolute bottom-20 left-4 z-20 flex flex-col items-start gap-2 md:bottom-4">
          {legendOpen && (
            <section
              aria-label="Soul Tree visual legend"
              className="pointer-events-auto w-72 rounded-xl border p-3.5 text-xs shadow-2xl"
              style={{
                background: "var(--surface-glass-strong)",
                borderColor: "var(--border-subtle)",
                backdropFilter: "blur(18px)",
                color: "var(--ink-secondary)",
              }}
            >
              <div className="mb-2 flex items-center justify-between">
                <span
                  className="text-xs font-semibold tracking-tight"
                  style={{
                    fontFamily: 'var(--font-display, "Space Grotesk Variable", sans-serif)',
                    color: "var(--ink-primary)",
                  }}
                >
                  Reading Your Canopy
                </span>
                <button
                  type="button"
                  aria-label="Close legend"
                  onClick={() => setLegendOpen(false)}
                  className="inline-flex h-5 w-5 cursor-pointer items-center justify-center border-0 bg-transparent p-0"
                  style={{ color: "var(--ink-muted)", minHeight: "1.25rem" }}
                >
                  <X className="h-3.5 w-3.5" aria-hidden="true" />
                </button>
              </div>
              <ul className="m-0 list-none space-y-2 p-0">
                <li className="flex items-center gap-2.5">
                  <span className="h-3 w-3 shrink-0 rounded-full bg-emerald-400 shadow-[0_0_10px_#34d399]" />
                  <span>
                    <strong style={{ color: "var(--ink-primary)" }}>Glowing leaf:</strong> points earned
                    (larger = deeper mastery)
                  </span>
                </li>
                <li className="flex items-center gap-2.5">
                  <span className="h-3 w-3 shrink-0 animate-pulse rounded-full bg-sky-400 shadow-[0_0_10px_#38bdf8]" />
                  <span>
                    <strong style={{ color: "var(--ink-primary)" }}>Breathing pulse:</strong> practiced within
                    the last 7 days
                  </span>
                </li>
                <li className="flex items-center gap-2.5">
                  <Sparkles className="h-3.5 w-3.5 shrink-0 text-amber-300" aria-hidden="true" />
                  <span>
                    <strong style={{ color: "var(--ink-primary)" }}>Inner star &amp; ring:</strong>{" "}
                    Dokim-verified check-ins
                  </span>
                </li>
                <li className="flex items-center gap-2.5">
                  <span className="h-3 w-3 shrink-0 rounded-full border border-dashed border-[var(--lime)] bg-[var(--lime-soft)]" />
                  <span>
                    <strong style={{ color: "var(--ink-primary)" }}>Cluster halo (+N):</strong> folded subtree
                    — double-click to drill in
                  </span>
                </li>
                <li className="flex items-center gap-2.5">
                  <span
                    className="relative inline-flex h-3.5 w-3.5 shrink-0 items-center justify-center rounded-full"
                    style={{
                      background:
                        "radial-gradient(circle, rgba(52, 211, 153, 0.55) 0%, rgba(52, 211, 153, 0.14) 68%, transparent 100%)",
                    }}
                  >
                    <span className="h-1 w-1 rounded-full bg-emerald-200" />
                  </span>
                  <span>
                    <strong style={{ color: "var(--ink-primary)" }}>Foliage cloud &amp; stars:</strong>{" "}
                    grouped skill constellation — hover to bloom or zoom in to part the canopy
                  </span>
                </li>
                <li className="flex items-center gap-2.5">
                  <span className="h-2.5 w-2.5 shrink-0 rounded-full border border-emerald-400/50 bg-emerald-400/20" />
                  <span>
                    <strong style={{ color: "var(--ink-primary)" }}>Faint bud:</strong> dormant growth
                    frontier awaiting practice
                  </span>
                </li>
              </ul>
            </section>
          )}

          <div className="flex flex-wrap items-center gap-2">
            <div
              className="pointer-events-auto flex items-center gap-1 rounded-xl border p-1 shadow-xl"
              style={{
                background: "var(--surface-glass)",
                borderColor: "var(--border-subtle)",
                backdropFilter: "blur(18px)",
              }}
            >
              <button
                type="button"
                aria-label="Zoom in"
                onClick={() => canvasRef.current?.zoomIn()}
                className="inline-flex h-8 w-8 cursor-pointer items-center justify-center rounded-xl border-0 bg-transparent p-0 transition-colors hover:bg-white/5"
                style={{ color: "var(--ink-primary)", minHeight: "2rem" }}
              >
                <Plus className="h-4 w-4" aria-hidden="true" />
              </button>
              <button
                type="button"
                aria-label="Zoom out"
                onClick={() => canvasRef.current?.zoomOut()}
                className="inline-flex h-8 w-8 cursor-pointer items-center justify-center rounded-xl border-0 bg-transparent p-0 transition-colors hover:bg-white/5"
                style={{ color: "var(--ink-primary)", minHeight: "2rem" }}
              >
                <Minus className="h-4 w-4" aria-hidden="true" />
              </button>
              <button
                type="button"
                aria-label="Fit Soul Tree to view"
                onClick={() => canvasRef.current?.fitView(true)}
                className="inline-flex h-8 cursor-pointer items-center gap-1 rounded-xl border-0 bg-transparent px-2.5 text-xs font-medium transition-colors hover:bg-white/5"
                style={{ color: "var(--ink-secondary)", minHeight: "2rem" }}
              >
                <Maximize2 className="h-3.5 w-3.5" aria-hidden="true" />
                Fit
              </button>
              <span
                className="mx-0.5 h-4 w-px"
                style={{ background: "var(--border-subtle)" }}
                aria-hidden="true"
              />
              <button
                type="button"
                aria-label="Toggle Soul Tree legend"
                aria-expanded={legendOpen}
                onClick={() => setLegendOpen((open) => !open)}
                className="inline-flex h-8 w-8 cursor-pointer items-center justify-center rounded-xl border-0 p-0 transition-colors"
                style={{
                  background: legendOpen ? "var(--surface-active)" : "transparent",
                  color: legendOpen ? "var(--lime)" : "var(--ink-secondary)",
                  minHeight: "2rem",
                }}
              >
                <HelpCircle className="h-4 w-4" aria-hidden="true" />
              </button>
            </div>

            {/* Progressive disclosure notice when massive canopies fold deep subtrees into +N cluster buds */}
            {mode === "full" && layout.collapsedNodeCount > 0 && (
              <div
                className="pointer-events-auto flex items-center gap-2 rounded-xl border px-3 py-1.5 font-mono text-[11px] shadow-lg"
                style={{
                  background: "var(--surface-glass)",
                  borderColor: "var(--border-subtle)",
                  color: "var(--ink-secondary)",
                  backdropFilter: "blur(16px)",
                }}
              >
                <span className="tabular-nums">
                  {formatCompactCount(layout.nodes.length)} / {formatCompactCount(layout.scopeCatalogNodes)}{" "}
                  shown · double-click <strong style={{ color: "var(--lime)" }}>+N</strong> to drill in
                </span>
                {layout.scopeCatalogNodes <= 2000 && (
                  <button
                    type="button"
                    onClick={() => setUnboundedCanopy(true)}
                    className="cursor-pointer rounded border px-1.5 py-0.5 text-[10px] font-medium transition-colors hover:border-[var(--lime)] hover:text-[var(--lime)]"
                    style={{
                      background: "transparent",
                      borderColor: "var(--border-hover)",
                      color: "var(--ink-primary)",
                    }}
                  >
                    Expand all
                  </button>
                )}
              </div>
            )}
          </div>
        </div>
      )}

      {/* Gentle Empty / Dormant Seed Call-to-Action */}
      {layout && isDormantEmpty && !selectedNode && (
        <div className="pointer-events-none absolute inset-x-4 bottom-16 z-20 flex justify-center sm:bottom-6">
          <div
            className="pointer-events-auto flex flex-col items-center gap-2.5 rounded-xl border px-5 py-3.5 text-center shadow-2xl sm:flex-row sm:text-left"
            style={{
              background: "var(--surface-glass-strong)",
              borderColor: "var(--border-subtle)",
              backdropFilter: "blur(18px)",
            }}
          >
            <div>
              <p
                className="m-0 text-sm font-semibold tracking-tight"
                style={{ fontFamily: 'var(--font-display, "Space Grotesk Variable", sans-serif)' }}
              >
                Your Soul Tree awaits its first spark
              </p>
              <p className="mt-0.5 mb-0 text-xs" style={{ color: "var(--ink-secondary)" }}>
                Complete a daily routine or task to illuminate your first glowing leaf.
              </p>
            </div>
            {canManage && (
              <button type="button" onClick={onAddTask} className="sanctuary-btn-primary shrink-0 text-xs">
                <Sparkles className="h-3.5 w-3.5" aria-hidden="true" />
                Add your first task
              </button>
            )}
          </div>
        </div>
      )}

      {/* Node Inspector Slide-Over Drawer (backed by full catalogIndex so mode/scope changes never drop it) */}
      {selectedNode && catalogIndex && (
        <NodeInspector
          conn={conn}
          node={selectedNode}
          index={catalogIndex}
          focusRootId={activeFocusId}
          credit={credit}
          theme={theme}
          canCheckIn={canCheckIn}
          dharmaDocked={dharmaDocked}
          onClose={() => setSelectedNodeId(null)}
          onCompleteTask={onCompleteTask}
          onTaskChanged={canManage ? onTaskChanged : undefined}
          onSelectNodeId={navigateToCatalogNode}
          onDrillDown={handleDrillDown}
          onStepUp={handleStepUp}
        />
      )}
    </section>
  );
}
