import { HelpCircle, List, Maximize2, Minus, Plus, Search, Sparkles, Trees, X } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { Connection, CreditFilter, SkillTree, Task } from "../api/client";
import { CanopyList } from "../components/soul-tree/CanopyList";
import { NodeInspector } from "../components/soul-tree/NodeInspector";
import { TreeCanvas, type TreeCanvasHandle } from "../components/soul-tree/TreeCanvas";
import { buildSoulTreeLayout, type LayoutNode, type TreeMode } from "../components/soul-tree/treeLayout";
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
  onAddTask: () => void;
  pulseSignal?: SoulTreePulse | null;
  dharmaDocked?: boolean;
  jumpToNodeId?: string | null;
  onJumpConsumed?: () => void;
}

const CREDIT_OPTIONS: ReadonlyArray<{ value: CreditFilter; label: string }> = [
  { value: "all", label: "All" },
  { value: "trusted", label: "Trusted" },
  { value: "verified", label: "Verified" },
];

export function SoulTree({
  conn,
  skillTree,
  credit,
  onCreditChange,
  theme,
  canCheckIn,
  canManage,
  onCompleteTask,
  onAddTask,
  pulseSignal,
  dharmaDocked = false,
  jumpToNodeId,
  onJumpConsumed,
}: SoulTreeProps) {
  const canvasRef = useRef<TreeCanvasHandle | null>(null);
  const pendingZoomIdRef = useRef<string | null>(null);

  const [mode, setMode] = useState<TreeMode>("living");
  const [view, setView] = useState<"tree" | "list">("tree");
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);
  const [searchQuery, setSearchQuery] = useState("");
  const [searchFocused, setSearchFocused] = useState(false);
  const [legendOpen, setLegendOpen] = useState(false);

  const isDark = theme === "dark";
  const aura = useMemo(() => computeAtmaAura(skillTree), [skillTree]);

  const layout = useMemo(() => (skillTree ? buildSoulTreeLayout(skillTree, mode) : null), [skillTree, mode]);

  // When searching in living mode, also index the full catalog so users can jump straight to any dormant node.
  const searchPool = useMemo<LayoutNode[]>(() => {
    if (!skillTree || !layout) return [];
    const q = searchQuery.trim().toLowerCase();
    if (!q) return [];
    const source = mode === "living" ? buildSoulTreeLayout(skillTree, "full").nodes : layout.nodes;
    return source
      .filter(
        (n) =>
          n.depth > 0 &&
          (n.name.toLowerCase().includes(q) ||
            n.path.toLowerCase().includes(q) ||
            n.category.toLowerCase().includes(q)),
      )
      .sort((a, b) => {
        const aStarts = a.name.toLowerCase().startsWith(q) ? 1 : 0;
        const bStarts = b.name.toLowerCase().startsWith(q) ? 1 : 0;
        if (aStarts !== bStarts) return bStarts - aStarts;
        if (b.points !== a.points) return b.points - a.points;
        return a.depth - b.depth;
      })
      .slice(0, 8);
  }, [layout, mode, searchQuery, skillTree]);

  // Execute queued camera jump after mode switches from "living" -> "full".
  useEffect(() => {
    const queuedId = pendingZoomIdRef.current;
    if (!queuedId || !layout) return;
    if (layout.byId.has(queuedId)) {
      pendingZoomIdRef.current = null;
      canvasRef.current?.zoomToNode(queuedId);
    }
  }, [layout]);

  // Support external jump requests from the ⌘K Command Palette.
  useEffect(() => {
    if (!jumpToNodeId || !layout) return;
    setSelectedNodeId(jumpToNodeId);
    if (view === "tree") {
      if (layout.byId.has(jumpToNodeId)) {
        canvasRef.current?.zoomToNode(jumpToNodeId);
      } else {
        pendingZoomIdRef.current = jumpToNodeId;
        setMode("full");
      }
    }
    onJumpConsumed?.();
  }, [jumpToNodeId, layout, onJumpConsumed, view]);

  const selectedNode = useMemo<LayoutNode | null>(() => {
    if (!selectedNodeId || !layout) return null;
    return layout.byId.get(selectedNodeId) ?? null;
  }, [layout, selectedNodeId]);

  const handleSelectNode = useCallback((node: LayoutNode | null) => {
    setSelectedNodeId(node ? node.id : null);
  }, []);

  const handleSelectById = useCallback(
    (id: string) => {
      setSelectedNodeId(id);
      if (view === "tree") {
        if (layout?.byId.has(id)) {
          canvasRef.current?.zoomToNode(id);
        } else {
          pendingZoomIdRef.current = id;
          setMode("full");
        }
      }
    },
    [layout, view],
  );

  const handlePickSearchResult = useCallback(
    (node: LayoutNode) => {
      setSearchFocused(false);
      setSearchQuery("");
      setSelectedNodeId(node.id);
      if (layout?.byId.has(node.id)) {
        if (view === "tree") canvasRef.current?.zoomToNode(node.id);
      } else {
        pendingZoomIdRef.current = node.id;
        setMode("full");
      }
    },
    [layout, view],
  );

  const isDormantEmpty = Boolean(skillTree && skillTree.points === 0 && skillTree.active_tasks === 0);

  const surfaceGlass = isDark
    ? "var(--surface-glass, rgba(16, 17, 16, 0.88))"
    : "var(--surface-glass, rgba(250, 250, 246, 0.92))";
  const borderSubtle = isDark ? "var(--border-subtle, #292c2b)" : "var(--border-subtle, #dadcd7)";
  const inkPrimary = isDark ? "var(--ink-primary, #f1f2eb)" : "var(--ink-primary, #141614)";
  const inkSecondary = isDark ? "var(--ink-secondary, #b7bcb9)" : "var(--ink-secondary, #4a504c)";
  const inkMuted = isDark ? "var(--ink-muted, #979c99)" : "var(--ink-muted, #6b726d)";
  const activeChipBg = isDark ? "var(--surface-active, #21271c)" : "var(--surface-active, #e6f2d8)";
  const activeChipColor = isDark ? "var(--lime, #c8fa84)" : "var(--lime, #3f6d13)";

  return (
    <section
      aria-label="Soul Tree"
      className="relative h-full min-h-[calc(100dvh-70px)] w-full overflow-hidden"
      style={{
        background: isDark ? "var(--bg-canvas, #101110)" : "var(--bg-canvas, #f5f5f0)",
        color: inkPrimary,
      }}
    >
      {/* Main Tree Canvas or Canopy List */}
      {!layout ? (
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
              color: inkSecondary,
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
            onSelectNode={handleSelectNode}
            pulseSignal={pulseSignal}
            dharmaDocked={dharmaDocked}
          />
        </div>
      ) : (
        <div className="h-full min-h-[calc(100dvh-70px)] w-full">
          <CanopyList
            layout={layout}
            theme={theme}
            searchQuery={searchQuery}
            selectedNodeId={selectedNodeId}
            onSelectNode={handleSelectNode}
            dharmaDocked={dharmaDocked}
          />
        </div>
      )}

      {/* Floating Top HUD Overlay (pointer-events-none wrapper so canvas pan/zoom works around controls) */}
      <div className="pointer-events-none absolute inset-x-3 top-3 z-20 flex flex-wrap items-start justify-between gap-2.5 sm:inset-x-4 sm:top-4">
        {/* Top-Left Atma Aura Pill */}
        <div
          className="pointer-events-auto flex flex-col gap-2 rounded-xl border px-3.5 py-2.5 shadow-xl"
          style={{
            background: surfaceGlass,
            borderColor: borderSubtle,
            backdropFilter: "blur(16px)",
            maxWidth: "min(23rem, calc(100vw - 1.5rem))",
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
                  className="shrink-0 text-xs font-semibold tabular-nums"
                  style={{
                    fontFamily: 'var(--font-mono, "IBM Plex Mono", monospace)',
                    color: aura.dormant ? inkSecondary : isDark ? aura.primaryColor : inkPrimary,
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
              borderColor: borderSubtle,
              background: isDark ? "#151716" : "rgba(16, 17, 16, 0.04)",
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
                    background: active ? activeChipBg : "transparent",
                    color: active ? activeChipColor : inkSecondary,
                    minHeight: "1.75rem",
                  }}
                >
                  {opt.label}
                </button>
              );
            })}
          </fieldset>
        </div>

        {/* Top-Right Control Bar */}
        <div
          className="pointer-events-auto flex flex-wrap items-center gap-2 rounded-xl border p-1.5 shadow-xl"
          style={{
            background: surfaceGlass,
            borderColor: borderSubtle,
            backdropFilter: "blur(16px)",
          }}
        >
          {/* Node Search Jump */}
          <div className="relative">
            <div
              className="flex items-center gap-1.5 rounded-lg border px-2.5 py-1"
              style={{
                borderColor: searchFocused ? "var(--lime, #c8fa84)" : borderSubtle,
                background: isDark ? "#191b1a" : "rgba(255, 255, 255, 0.85)",
              }}
            >
              <Search className="h-3.5 w-3.5 shrink-0 opacity-65" aria-hidden="true" />
              <input
                type="search"
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                onFocus={() => setSearchFocused(true)}
                onBlur={() => {
                  window.setTimeout(() => setSearchFocused(false), 160);
                }}
                placeholder="Jump to leaf…"
                aria-label="Search Soul Tree nodes"
                className="m-0 w-32 border-0 bg-transparent p-0 text-xs outline-none sm:w-40"
                style={{ color: inkPrimary }}
              />
              {searchQuery && (
                <button
                  type="button"
                  aria-label="Clear search"
                  onClick={() => setSearchQuery("")}
                  className="inline-flex h-4 w-4 cursor-pointer items-center justify-center border-0 bg-transparent p-0"
                  style={{ color: inkMuted, minHeight: "1rem" }}
                >
                  <X className="h-3 w-3" aria-hidden="true" />
                </button>
              )}
            </div>

            {searchFocused && searchQuery.trim().length > 0 && view === "tree" && (
              <div
                role="listbox"
                aria-label="Matching Soul Tree nodes"
                className="absolute right-0 left-0 z-40 mt-1.5 max-h-64 overflow-y-auto rounded-xl border p-1 shadow-2xl"
                style={{
                  background: isDark ? "rgba(12, 20, 18, 0.96)" : "rgba(255, 253, 248, 0.98)",
                  borderColor: borderSubtle,
                  backdropFilter: "blur(18px)",
                  minWidth: "15rem",
                }}
              >
                {searchPool.length === 0 ? (
                  <div className="px-3 py-2 text-xs" style={{ color: inkMuted }}>
                    No matching leaves found.
                  </div>
                ) : (
                  searchPool.map((item) => {
                    const pal = domainPalette(item.category);
                    return (
                      <button
                        key={item.id}
                        type="button"
                        role="option"
                        aria-selected={item.id === selectedNodeId}
                        onMouseDown={(e) => {
                          e.preventDefault();
                          handlePickSearchResult(item);
                        }}
                        className="flex w-full cursor-pointer items-center justify-between gap-2 rounded-lg border-0 bg-transparent px-2.5 py-2 text-left text-xs transition-colors hover:bg-white/5"
                        style={{ color: inkPrimary, minHeight: "2rem" }}
                      >
                        <span className="flex min-w-0 items-center gap-2">
                          <span
                            className="h-2 w-2 shrink-0 rounded-full"
                            style={{ backgroundColor: pal.base }}
                          />
                          <span className="truncate font-medium">{item.name}</span>
                        </span>
                        <span
                          className="shrink-0 text-[11px] tabular-nums"
                          style={{
                            fontFamily: "var(--font-mono, monospace)",
                            color: item.isLit ? (isDark ? pal.core : pal.deep) : inkMuted,
                          }}
                        >
                          {Math.round(item.points)}
                        </span>
                      </button>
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
              borderColor: borderSubtle,
              background: isDark ? "#151716" : "rgba(16, 17, 16, 0.04)",
            }}
          >
            <button
              type="button"
              aria-pressed={mode === "living"}
              onClick={() => setMode("living")}
              className="cursor-pointer rounded-md border-0 px-2.5 py-1 text-xs font-medium"
              style={{
                background: mode === "living" ? activeChipBg : "transparent",
                color: mode === "living" ? activeChipColor : inkSecondary,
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
                background: mode === "full" ? activeChipBg : "transparent",
                color: mode === "full" ? activeChipColor : inkSecondary,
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
              borderColor: borderSubtle,
              background: isDark ? "#151716" : "rgba(16, 17, 16, 0.04)",
            }}
          >
            <button
              type="button"
              aria-pressed={view === "tree"}
              onClick={() => setView("tree")}
              className="inline-flex cursor-pointer items-center gap-1 rounded-md border-0 px-2.5 py-1 text-xs font-medium"
              style={{
                background: view === "tree" ? activeChipBg : "transparent",
                color: view === "tree" ? activeChipColor : inkSecondary,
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
                background: view === "list" ? activeChipBg : "transparent",
                color: view === "list" ? activeChipColor : inkSecondary,
                minHeight: "1.75rem",
              }}
            >
              <List className="h-3.5 w-3.5" aria-hidden="true" />
              List
            </button>
          </fieldset>
        </div>
      </div>

      {/* Bottom-Left Canvas Zoom & Visual Legend Controls */}
      {layout && view === "tree" && (
        <div className="pointer-events-none absolute bottom-20 left-4 z-20 flex flex-col items-start gap-2 md:bottom-4">
          {legendOpen && (
            <section
              aria-label="Soul Tree visual legend"
              className="pointer-events-auto w-64 rounded-xl border p-3.5 text-xs shadow-2xl"
              style={{
                background: surfaceGlass,
                borderColor: borderSubtle,
                backdropFilter: "blur(18px)",
                color: inkSecondary,
              }}
            >
              <div className="mb-2 flex items-center justify-between">
                <span
                  className="text-xs font-semibold tracking-tight"
                  style={{
                    fontFamily: 'var(--font-display, "Space Grotesk Variable", sans-serif)',
                    color: inkPrimary,
                  }}
                >
                  Reading Your Canopy
                </span>
                <button
                  type="button"
                  aria-label="Close legend"
                  onClick={() => setLegendOpen(false)}
                  className="inline-flex h-5 w-5 cursor-pointer items-center justify-center border-0 bg-transparent p-0"
                  style={{ color: inkMuted, minHeight: "1.25rem" }}
                >
                  <X className="h-3.5 w-3.5" aria-hidden="true" />
                </button>
              </div>
              <ul className="m-0 list-none space-y-2 p-0">
                <li className="flex items-center gap-2.5">
                  <span className="h-3 w-3 shrink-0 rounded-full bg-emerald-400 shadow-[0_0_10px_#34d399]" />
                  <span>
                    <strong style={{ color: inkPrimary }}>Glowing leaf:</strong> points earned (larger =
                    deeper mastery)
                  </span>
                </li>
                <li className="flex items-center gap-2.5">
                  <span className="h-3 w-3 shrink-0 animate-pulse rounded-full bg-sky-400 shadow-[0_0_10px_#38bdf8]" />
                  <span>
                    <strong style={{ color: inkPrimary }}>Breathing pulse:</strong> practiced within the last
                    7 days
                  </span>
                </li>
                <li className="flex items-center gap-2.5">
                  <Sparkles className="h-3.5 w-3.5 shrink-0 text-amber-300" aria-hidden="true" />
                  <span>
                    <strong style={{ color: inkPrimary }}>Inner star &amp; ring:</strong> Dokim-verified
                    check-ins
                  </span>
                </li>
                <li className="flex items-center gap-2.5">
                  <span className="h-2.5 w-2.5 shrink-0 rounded-full border border-emerald-400/50 bg-emerald-400/20" />
                  <span>
                    <strong style={{ color: inkPrimary }}>Faint bud:</strong> dormant growth frontier awaiting
                    practice
                  </span>
                </li>
              </ul>
            </section>
          )}

          <div
            className="pointer-events-auto flex items-center gap-1 rounded-xl border p-1 shadow-xl"
            style={{
              background: surfaceGlass,
              borderColor: borderSubtle,
              backdropFilter: "blur(18px)",
            }}
          >
            <button
              type="button"
              aria-label="Zoom in"
              onClick={() => canvasRef.current?.zoomIn()}
              className="inline-flex h-8 w-8 cursor-pointer items-center justify-center rounded-xl border-0 bg-transparent p-0 transition-colors hover:bg-white/5"
              style={{ color: inkPrimary, minHeight: "2rem" }}
            >
              <Plus className="h-4 w-4" aria-hidden="true" />
            </button>
            <button
              type="button"
              aria-label="Zoom out"
              onClick={() => canvasRef.current?.zoomOut()}
              className="inline-flex h-8 w-8 cursor-pointer items-center justify-center rounded-xl border-0 bg-transparent p-0 transition-colors hover:bg-white/5"
              style={{ color: inkPrimary, minHeight: "2rem" }}
            >
              <Minus className="h-4 w-4" aria-hidden="true" />
            </button>
            <button
              type="button"
              aria-label="Fit Soul Tree to view"
              onClick={() => canvasRef.current?.fitView(true)}
              className="inline-flex h-8 cursor-pointer items-center gap-1 rounded-xl border-0 bg-transparent px-2.5 text-xs font-medium transition-colors hover:bg-white/5"
              style={{ color: inkSecondary, minHeight: "2rem" }}
            >
              <Maximize2 className="h-3.5 w-3.5" aria-hidden="true" />
              Fit
            </button>
            <span className="mx-0.5 h-4 w-px" style={{ background: borderSubtle }} aria-hidden="true" />
            <button
              type="button"
              aria-label="Toggle Soul Tree legend"
              aria-expanded={legendOpen}
              onClick={() => setLegendOpen((open) => !open)}
              className="inline-flex h-8 w-8 cursor-pointer items-center justify-center rounded-xl border-0 p-0 transition-colors"
              style={{
                background: legendOpen ? activeChipBg : "transparent",
                color: legendOpen ? activeChipColor : inkSecondary,
                minHeight: "2rem",
              }}
            >
              <HelpCircle className="h-4 w-4" aria-hidden="true" />
            </button>
          </div>
        </div>
      )}

      {/* Gentle Empty / Dormant Seed Call-to-Action */}
      {layout && isDormantEmpty && !selectedNode && (
        <div className="pointer-events-none absolute inset-x-4 bottom-16 z-20 flex justify-center sm:bottom-6">
          <div
            className="pointer-events-auto flex flex-col items-center gap-2.5 rounded-xl border px-5 py-3.5 text-center shadow-2xl sm:flex-row sm:text-left"
            style={{
              background: surfaceGlass,
              borderColor: borderSubtle,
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
              <p className="mt-0.5 mb-0 text-xs" style={{ color: inkSecondary }}>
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

      {/* Node Inspector Slide-Over Drawer */}
      {selectedNode && layout && (
        <NodeInspector
          conn={conn}
          node={selectedNode}
          credit={credit}
          theme={theme}
          canCheckIn={canCheckIn}
          dharmaDocked={dharmaDocked}
          onClose={() => setSelectedNodeId(null)}
          onCompleteTask={onCompleteTask}
          onSelectNodeId={handleSelectById}
          nodesById={layout.byId}
        />
      )}
    </section>
  );
}
