import { ChevronDown, ChevronRight, Sparkles } from "lucide-react";
import { useMemo, useState } from "react";
import { domainPalette } from "../../theme/domains";
import type { LayoutNode, TreeLayout } from "./treeLayout";

export interface CanopyListProps {
  layout: TreeLayout;
  theme: "dark" | "light";
  searchQuery: string;
  selectedNodeId: string | null;
  onSelectNode: (node: LayoutNode) => void;
  dharmaDocked?: boolean;
}

interface OutlineNode {
  node: LayoutNode;
  children: OutlineNode[];
}

function formatShortRecency(iso: string | null): string {
  if (!iso) return "";
  const ts = Date.parse(iso);
  if (Number.isNaN(ts)) return "";
  const days = Math.floor((Date.now() - ts) / 86_400_000);
  if (days <= 0) return "today";
  if (days === 1) return "1d ago";
  if (days < 30) return `${days}d ago`;
  return `${Math.floor(days / 30)}mo ago`;
}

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

export function CanopyList({
  layout,
  theme,
  searchQuery,
  selectedNodeId,
  onSelectNode,
  dharmaDocked = false,
}: CanopyListProps) {
  const isDark = theme === "dark";
  const normalizedQuery = searchQuery.trim().toLowerCase();

  // Build hierarchical tree structure from layout.nodes preserving order and sorting lit branches first.
  const roots = useMemo<OutlineNode[]>(() => {
    const childrenMap = new Map<string, LayoutNode[]>();
    for (const n of layout.nodes) {
      if (!n.parentId) continue;
      const list = childrenMap.get(n.parentId);
      if (list) list.push(n);
      else childrenMap.set(n.parentId, [n]);
    }

    const build = (parentId: string): OutlineNode[] => {
      const kids = [...(childrenMap.get(parentId) ?? [])].sort((a, b) => {
        if (b.points !== a.points) return b.points - a.points;
        if (b.activeTasks !== a.activeTasks) return b.activeTasks - a.activeTasks;
        return a.name.localeCompare(b.name);
      });
      return kids.map((child) => ({
        node: child,
        children: build(child.id),
      }));
    };

    return build("root");
  }, [layout]);

  // Expand all L1 domains by default so the canopy feels immediately open and scannable.
  const [expanded, setExpanded] = useState<Set<string>>(() => {
    const initial = new Set<string>();
    for (const n of layout.nodes) {
      if (n.depth === 1) initial.add(n.id);
    }
    return initial;
  });

  // Filter outline when searching; keep any branch whose name/path or descendant matches.
  const filteredRoots = useMemo<OutlineNode[]>(() => {
    if (!normalizedQuery) return roots;
    const filterBranch = (item: OutlineNode): OutlineNode | null => {
      const selfMatch =
        item.node.name.toLowerCase().includes(normalizedQuery) ||
        item.node.path.toLowerCase().includes(normalizedQuery);
      const matchingChildren = item.children.map(filterBranch).filter((c): c is OutlineNode => c !== null);
      if (selfMatch || matchingChildren.length > 0) {
        return { node: item.node, children: matchingChildren };
      }
      return null;
    };
    return roots.map(filterBranch).filter((c): c is OutlineNode => c !== null);
  }, [normalizedQuery, roots]);

  const toggleExpand = (id: string) => {
    setExpanded((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const borderSubtle = isDark
    ? "var(--border-subtle, rgba(214, 232, 224, 0.09))"
    : "var(--border-subtle, rgba(22, 36, 28, 0.1))";
  const inkPrimary = isDark ? "var(--ink-primary, #edf3ee)" : "var(--ink-primary, #16201c)";
  const inkSecondary = isDark ? "var(--ink-secondary, #99aba2)" : "var(--ink-secondary, #4c5e56)";
  const inkMuted = isDark ? "var(--ink-muted, #64786e)" : "var(--ink-muted, #74867d)";
  const surfaceGlass = isDark
    ? "var(--surface-glass, rgba(14, 23, 21, 0.78))"
    : "var(--surface-glass, rgba(255, 253, 248, 0.88))";
  const highlightBg = isDark ? "rgba(52, 211, 153, 0.28)" : "rgba(52, 211, 153, 0.32)";

  const renderBranch = (item: OutlineNode, level: number) => {
    const { node, children } = item;
    const hasChildren = children.length > 0;
    const isExpanded = normalizedQuery.length > 0 || expanded.has(node.id);
    const isSelected = node.id === selectedNodeId;
    const palette = domainPalette(node.category);
    const creditSum = node.verifiedPoints + node.selfVerifiedPoints + node.unverifiedPoints;
    const verifiedRatio = creditSum > 0 ? (node.verifiedPoints + node.selfVerifiedPoints) / creditSum : 0;
    const recency = formatShortRecency(node.lastCompletedAt);

    return (
      <li key={node.id}>
        <div
          className="group flex items-center gap-2 rounded-xl border px-3 py-2.5 transition-colors"
          style={{
            marginLeft: `${(level - 1) * 1.15}rem`,
            background: isSelected ? (isDark ? `${palette.base}20` : `${palette.base}1c`) : surfaceGlass,
            borderColor: isSelected ? palette.base : borderSubtle,
            backdropFilter: "blur(14px)",
          }}
        >
          {hasChildren ? (
            <button
              type="button"
              aria-label={`${isExpanded ? "Collapse" : "Expand"} ${node.name}`}
              aria-expanded={isExpanded}
              onClick={() => toggleExpand(node.id)}
              className="inline-flex h-6 w-6 shrink-0 cursor-pointer items-center justify-center rounded-md border-0 bg-transparent p-0"
              style={{ color: inkSecondary, minHeight: "1.5rem" }}
            >
              {isExpanded ? (
                <ChevronDown className="h-4 w-4" aria-hidden="true" />
              ) : (
                <ChevronRight className="h-4 w-4" aria-hidden="true" />
              )}
            </button>
          ) : (
            <span className="inline-block h-6 w-6 shrink-0" aria-hidden="true" />
          )}

          <button
            type="button"
            aria-current={isSelected ? "true" : undefined}
            onClick={() => onSelectNode(node)}
            className="flex min-w-0 flex-1 cursor-pointer items-center justify-between gap-3 border-0 bg-transparent p-0 text-left"
            style={{ color: inkPrimary, minHeight: "1.75rem" }}
          >
            <div className="flex min-w-0 items-center gap-2.5">
              {/* Botanical glow dot / dormant bud indicator */}
              <span
                className="inline-flex h-3 w-3 shrink-0 items-center justify-center rounded-full"
                style={{
                  backgroundColor: node.isLit ? palette.base : "transparent",
                  border: node.isLit ? `1px solid ${palette.core}` : `1.5px solid ${palette.base}88`,
                  boxShadow: node.isLit && isDark ? `0 0 8px ${palette.base}99` : "none",
                  opacity: node.isLit || node.activeTasks > 0 ? 1 : 0.45,
                }}
              />

              <span
                className={`truncate ${node.depth === 1 ? "text-base font-semibold" : "text-sm font-medium"}`}
                style={{
                  fontFamily:
                    node.depth === 1
                      ? 'var(--font-display, "Fraunces", Georgia, serif)'
                      : "var(--font-sans, sans-serif)",
                  opacity: node.isLit || node.activeTasks > 0 || node.depth === 1 ? 1 : 0.72,
                }}
              >
                <HighlightMatch text={node.name} query={searchQuery} highlightBg={highlightBg} />
              </span>

              {node.hasVerified && (
                <span
                  title="Contains Dokim-verified points"
                  className="inline-flex shrink-0 items-center"
                  style={{ color: isDark ? palette.core : palette.deep }}
                >
                  <Sparkles className="h-3.5 w-3.5" aria-hidden="true" />
                </span>
              )}

              {node.activeTasks > 0 && (
                <span
                  className="shrink-0 rounded-full border px-2 py-0.5 text-[11px]"
                  style={{ borderColor: borderSubtle, color: inkSecondary }}
                >
                  {node.activeTasks} active
                </span>
              )}
            </div>

            <div className="flex shrink-0 items-center gap-3">
              {recency && (
                <span className="hidden text-xs sm:inline" style={{ color: inkMuted }}>
                  {recency}
                </span>
              )}

              {/* Mini verified vs unverified bar */}
              {creditSum > 0 && (
                <span
                  className="hidden h-1.5 w-12 overflow-hidden rounded-full sm:inline-flex"
                  style={{ background: isDark ? "rgba(214,232,224,0.12)" : "rgba(22,36,28,0.12)" }}
                  title={`${Math.round(node.verifiedPoints + node.selfVerifiedPoints)} trusted / ${Math.round(node.unverifiedPoints)} unverified`}
                >
                  <span style={{ width: `${verifiedRatio * 100}%`, backgroundColor: palette.base }} />
                </span>
              )}

              <span
                className="min-w-[3.5rem] text-right text-xs font-semibold tabular-nums"
                style={{
                  fontFamily: 'var(--font-mono, "JetBrains Mono", monospace)',
                  color: node.isLit ? (isDark ? palette.core : palette.deep) : inkMuted,
                }}
              >
                {Math.round(node.points)} pts
              </span>
            </div>
          </button>
        </div>

        {hasChildren && isExpanded && (
          <ul className="m-0 mt-1.5 list-none space-y-1.5 p-0">
            {children.map((child) => renderBranch(child, level + 1))}
          </ul>
        )}
      </li>
    );
  };

  return (
    <div
      className="h-full w-full overflow-y-auto px-4 pt-28 pb-24 sm:px-6"
      style={{
        paddingRight: dharmaDocked ? "min(25rem, 40vw)" : undefined,
        background: isDark
          ? "var(--bg-radial, radial-gradient(ellipse 80% 70% at 50% 82%, rgba(20, 44, 36, 0.55) 0%, #080d0c 72%))"
          : "var(--bg-radial, radial-gradient(ellipse 80% 70% at 50% 82%, rgba(214, 231, 218, 0.65) 0%, #f4f1e8 72%))",
        color: inkPrimary,
      }}
    >
      <div className="mx-auto max-w-3xl">
        <div className="mb-4 flex items-center justify-between text-xs" style={{ color: inkSecondary }}>
          <span>
            Showing {layout.nodes.length - 1} {layout.mode === "living" ? "living" : "catalog"} branches
          </span>
          {normalizedQuery && <span>Filtering by “{searchQuery.trim()}”</span>}
        </div>

        {filteredRoots.length === 0 ? (
          <div
            className="rounded-2xl border px-6 py-10 text-center text-sm"
            style={{ background: surfaceGlass, borderColor: borderSubtle, color: inkSecondary }}
          >
            No Soul Tree branches match “{searchQuery.trim()}”.
          </div>
        ) : (
          <ul aria-label="Soul Tree canopy list" className="m-0 list-none space-y-2 p-0">
            {filteredRoots.map((item) => renderBranch(item, 1))}
          </ul>
        )}
      </div>
    </div>
  );
}
