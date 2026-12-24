import { hierarchy, tree } from "d3-hierarchy";
import type { SkillTree } from "../../api/client";
import {
  buildSoulTreeIndex,
  type CatalogNode,
  type RecencyTier,
  type SoulTreeIndex,
  type TreeNodeKind,
} from "./treeIndex";

export type TreeMode = "living" | "full";
export type { RecencyTier, TreeNodeKind };

export interface LayoutNode {
  id: string;
  kind: TreeNodeKind;
  tagId: number | null;
  category: string;
  name: string;
  path: string;
  pathSegments: string[];
  x: number;
  y: number;
  /** Depth relative to the current focus root (0 = focus root). */
  depth: number;
  /** Absolute depth in the full Soul Tree catalog (0 = Atma Heart). */
  catalogDepth: number;
  /** Outward growth tangent angle in radians (0 = right, -PI/2 = up) for orienting pointed leaves. */
  angle: number;
  /** Visual leaf radius in world coordinates. */
  radius: number;
  points: number;
  verifiedPoints: number;
  selfVerifiedPoints: number;
  unverifiedPoints: number;
  completedTasks: number;
  verifiedCompletions: number;
  activeTasks: number;
  lastCompletedAt: string | null;
  recency: RecencyTier;
  isLit: boolean;
  hasVerified: boolean;
  isLeaf: boolean;
  parentId: string | null;
  /** Full global ancestry (nearest parent first, ending in "root"). */
  ancestorIds: string[];
  /** Direct children count in the full catalog (whether currently rendered or collapsed). */
  directChildCount: number;
  /** Total descendants in the full catalog strictly below this node. */
  totalDescendantCount: number;
  /** Total lit descendants in the full catalog strictly below this node. */
  litDescendantCount: number;
  /** Count of pruned/collapsed descendants in the current view (0 when fully expanded). */
  hiddenChildren: number;
  /** True when this node folds unrendered descendants and can be drilled into. */
  isCluster: boolean;
}

export interface LayoutEdge {
  id: string;
  sourceId: string;
  targetId: string;
  category: string;
  x1: number;
  y1: number;
  cx1: number;
  cy1: number;
  cx2: number;
  cy2: number;
  x2: number;
  y2: number;
  /** Precomputed cubic bounding box for O(1) frustum culling during rendering. */
  minX: number;
  maxX: number;
  minY: number;
  maxY: number;
  widthStart: number;
  widthEnd: number;
  width: number;
  isLit: boolean;
  hasVerified: boolean;
  depth: number;
  points: number;
}

export interface TreeBounds {
  minX: number;
  maxX: number;
  minY: number;
  maxY: number;
  width: number;
  height: number;
}

export interface TreeLayout {
  mode: TreeMode;
  focusRootId: string;
  focusNode: LayoutNode;
  nodes: LayoutNode[];
  edges: LayoutEdge[];
  byId: Map<string, LayoutNode>;
  byTagId: Map<number, LayoutNode>;
  byCategory: Map<string, LayoutNode>;
  bounds: TreeBounds;
  maxDepth: number;
  totalCatalogNodes: number;
  /** Total nodes in the catalog within the active focus scope (including focus root). */
  scopeCatalogNodes: number;
  /** Number of nodes inside the active scope folded into collapsed cluster buds. */
  collapsedNodeCount: number;
  litNodeCount: number;
  crownY: number;
}

export interface BuildLayoutOptions {
  /** Reuse a pre-built SoulTreeIndex to skip O(N) re-indexing across mode/focus switches. */
  index?: SoulTreeIndex;
  /** Focus the organic canopy on any branch node ("root" = global Atma Heart). */
  focusRootId?: string | null;
  /**
   * Optional node budget for progressive disclosure in "full" mode (e.g. 420 on a 10,000-node tree).
   * Unset / Infinity lays out every node in the scope.
   */
  maxVisibleNodes?: number;
}

interface WorkingNode {
  catalog: CatalogNode;
  hiddenChildren: number;
  children: WorkingNode[];
}

const LIVING_BUD_LIMIT_L1 = 3;
const LIVING_BUD_LIMIT_DEEP = 2;

/** Default interactive canopy budget when exploring massive (>450-node) scopes in Full mode. */
export const PROGRESSIVE_CANOPY_BUDGET = 420;

/** Deterministic FNV-1a 32-bit hash returning a stable float in [-1, 1]. */
export function seededJitter(key: string, salt = 0): number {
  let h = (2166136261 ^ salt) >>> 0;
  for (let i = 0; i < key.length; i += 1) {
    h ^= key.charCodeAt(i);
    h = Math.imul(h, 16777619) >>> 0;
  }
  return (h / 0xffffffff) * 2 - 1;
}

function buildFullWorkingTree(index: SoulTreeIndex, node: CatalogNode): WorkingNode {
  const children: WorkingNode[] = [];
  for (const childId of node.childIds) {
    const child = index.byId.get(childId);
    if (child) children.push(buildFullWorkingTree(index, child));
  }
  return {
    catalog: node,
    hiddenChildren: 0,
    children,
  };
}

function pruneForLiving(
  index: SoulTreeIndex,
  node: CatalogNode,
  relDepth: number,
  scopeHasActivity: boolean,
): WorkingNode {
  const childCatalogs: CatalogNode[] = [];
  for (const childId of node.childIds) {
    const child = index.byId.get(childId);
    if (child) childCatalogs.push(child);
  }

  if (relDepth === 0) {
    // Always keep all immediate children of the focus root so primary boughs stay balanced.
    return {
      catalog: node,
      hiddenChildren: 0,
      children: childCatalogs.map((child) => pruneForLiving(index, child, 1, scopeHasActivity)),
    };
  }

  const activeChildren: CatalogNode[] = [];
  const dormantChildren: CatalogNode[] = [];

  for (const child of childCatalogs) {
    if (child.subtreeActive) {
      activeChildren.push(child);
    } else {
      dormantChildren.push(child);
    }
  }

  const allowBuds = relDepth === 1 || node.subtreeActive || !scopeHasActivity;
  const budLimit = relDepth === 1 ? LIVING_BUD_LIMIT_L1 : LIVING_BUD_LIMIT_DEEP;
  const keptDormant = allowBuds ? dormantChildren.slice(0, budLimit) : [];
  const droppedDormant = allowBuds ? dormantChildren.slice(budLimit) : dormantChildren;

  let hiddenChildren = 0;
  for (const dropped of droppedDormant) {
    hiddenChildren += 1 + dropped.descendantCount;
  }

  const nextChildren: WorkingNode[] = [];
  for (const active of activeChildren) {
    nextChildren.push(pruneForLiving(index, active, relDepth + 1, scopeHasActivity));
  }
  for (const bud of keptDormant) {
    nextChildren.push({
      catalog: bud,
      hiddenChildren: bud.descendantCount,
      children: [],
    });
  }

  return {
    catalog: node,
    hiddenChildren,
    children: nextChildren,
  };
}

/**
 * Breadth-first progressive disclosure for massive scopes (e.g. 1,000–10,000+ nodes).
 * Keeps the canopy sculptural and legible by always rendering primary boughs + lit branches
 * and folding deep/dormant subtrees into clickable "+N" cluster buds.
 */
function pruneForBudget(
  index: SoulTreeIndex,
  focusCatalog: CatalogNode,
  maxVisibleNodes: number,
): WorkingNode {
  const budget = Math.max(24, Math.floor(maxVisibleNodes));
  const rootWork: WorkingNode = {
    catalog: focusCatalog,
    hiddenChildren: 0,
    children: [],
  };

  let count = 1;
  const frontier: Array<{ work: WorkingNode; depth: number }> = [];

  const getChildren = (cat: CatalogNode): CatalogNode[] => {
    const list: CatalogNode[] = [];
    for (const id of cat.childIds) {
      const child = index.byId.get(id);
      if (child) list.push(child);
    }
    return list;
  };

  // Always expand depth-1 children of the focus root (capped only if direct fanout exceeds budget).
  const directChildren = getChildren(focusCatalog);
  const directSorted = [...directChildren].sort((a, b) => {
    if (a.subtreeActive !== b.subtreeActive) return a.subtreeActive ? -1 : 1;
    if (b.points !== a.points) return b.points - a.points;
    if (b.descendantCount !== a.descendantCount) return b.descendantCount - a.descendantCount;
    return 0;
  });

  const keepDirectCount = Math.min(directSorted.length, Math.max(8, budget - 1));
  const keptDirectIds = new Set(directSorted.slice(0, keepDirectCount).map((c) => c.id));
  let hiddenAtRoot = 0;

  for (const child of directChildren) {
    if (!keptDirectIds.has(child.id)) {
      hiddenAtRoot += 1 + child.descendantCount;
      continue;
    }
    const childWork: WorkingNode = {
      catalog: child,
      hiddenChildren: child.descendantCount,
      children: [],
    };
    rootWork.children.push(childWork);
    count += 1;
    if (child.childIds.length > 0) {
      frontier.push({ work: childWork, depth: 1 });
    }
  }
  rootWork.hiddenChildren = hiddenAtRoot;

  // Progressively expand deeper branches level-by-level, prioritizing lit/active branches first.
  while (frontier.length > 0 && count < budget) {
    frontier.sort((a, b) => {
      if (a.depth !== b.depth) return a.depth - b.depth;
      if (a.work.catalog.subtreeActive !== b.work.catalog.subtreeActive) {
        return a.work.catalog.subtreeActive ? -1 : 1;
      }
      if (b.work.catalog.points !== a.work.catalog.points) {
        return b.work.catalog.points - a.work.catalog.points;
      }
      if (b.work.catalog.litDescendantCount !== a.work.catalog.litDescendantCount) {
        return b.work.catalog.litDescendantCount - a.work.catalog.litDescendantCount;
      }
      return b.work.catalog.descendantCount - a.work.catalog.descendantCount;
    });

    const next = frontier.shift();
    if (!next) break;
    const { work, depth } = next;
    const kids = getChildren(work.catalog);
    if (kids.length === 0) continue;

    const remaining = budget - count;
    if (remaining <= 0) break;

    if (kids.length <= remaining) {
      work.hiddenChildren = 0;
      for (const kid of kids) {
        const kidWork: WorkingNode = {
          catalog: kid,
          hiddenChildren: kid.descendantCount,
          children: [],
        };
        work.children.push(kidWork);
        count += 1;
        if (kid.childIds.length > 0) {
          frontier.push({ work: kidWork, depth: depth + 1 });
        }
      }
    } else if (work.catalog.subtreeActive && remaining >= 2) {
      // Partial expansion for an active branch: show its active kids plus top siblings within budget.
      const prioritized = [...kids].sort((a, b) => {
        if (a.subtreeActive !== b.subtreeActive) return a.subtreeActive ? -1 : 1;
        if (b.points !== a.points) return b.points - a.points;
        return b.descendantCount - a.descendantCount;
      });
      const keptSet = new Set(prioritized.slice(0, remaining).map((k) => k.id));
      let skippedDesc = 0;
      for (const kid of kids) {
        if (!keptSet.has(kid.id)) {
          skippedDesc += 1 + kid.descendantCount;
          continue;
        }
        const kidWork: WorkingNode = {
          catalog: kid,
          hiddenChildren: kid.descendantCount,
          children: [],
        };
        work.children.push(kidWork);
        count += 1;
        if (kid.childIds.length > 0) {
          frontier.push({ work: kidWork, depth: depth + 1 });
        }
      }
      work.hiddenChildren = skippedDesc;
    }
    // Otherwise leave `work` as a clean collapsed cluster bud with its full descendant count.
  }

  return rootWork;
}

function computeLeafRadius(node: CatalogNode, depth: number, isCluster: boolean): number {
  if (depth === 0) return 15;
  let r: number;
  if (node.points > 0) {
    const base = depth === 1 ? 7.6 : 5.2;
    r = Math.min(16, base + Math.log1p(node.points) * 1.65);
  } else if (node.activeTasks > 0) {
    r = depth === 1 ? 6.4 : 4.8;
  } else {
    r = depth === 1 ? 5.4 : 3.4;
  }
  if (isCluster) {
    return Math.min(
      15,
      Math.max(r, depth === 1 ? 7.2 : 5.6) + Math.min(2.6, Math.log10(node.descendantCount + 1)),
    );
  }
  return r;
}

function edgeStrokeWidths(depth: number, points: number): { start: number; end: number } {
  const boost = Math.min(3.2, Math.log1p(points) * 0.42);
  if (depth <= 1) {
    return { start: 12.5 + boost * 0.45, end: 5.8 + boost * 0.65 };
  }
  if (depth === 2) {
    return { start: 5.4 + boost * 0.5, end: 2.9 + boost * 0.42 };
  }
  if (depth === 3) {
    return { start: 2.9 + boost * 0.32, end: 1.7 + boost * 0.25 };
  }
  return { start: 1.7 + boost * 0.2, end: 1.15 + boost * 0.14 };
}

/**
 * Build the pure organic botanical Soul Tree layout.
 * - Focus root (default global "root") sits at (0, 0); the canopy grows upward toward negative Y.
 * - Supports subtree drill-down (`focusRootId`) and progressive cluster budgeting (`maxVisibleNodes`).
 * - Scales cleanly from 1 node to 10,000+ nodes in O(N) time with finite, non-overlapping geometry.
 */
export function buildSoulTreeLayout(
  treeData: SkillTree,
  mode: TreeMode = "living",
  nowMs = Date.now(),
  options: BuildLayoutOptions = {},
): TreeLayout {
  const index = options.index ?? buildSoulTreeIndex(treeData, nowMs);
  const requestedFocusId = options.focusRootId ?? "root";
  const focusCatalog = index.byId.get(requestedFocusId) ?? index.byId.get("root");
  if (!focusCatalog) {
    throw new Error("SoulTreeIndex missing root node");
  }

  const scopeCatalogNodes = 1 + focusCatalog.descendantCount;
  const maxVisible = options.maxVisibleNodes ?? Number.POSITIVE_INFINITY;

  let workingRoot: WorkingNode;
  if (mode === "living") {
    workingRoot = pruneForLiving(index, focusCatalog, 0, focusCatalog.subtreeActive);
  } else if (Number.isFinite(maxVisible) && scopeCatalogNodes > maxVisible) {
    workingRoot = pruneForBudget(index, focusCatalog, maxVisible);
  } else {
    workingRoot = buildFullWorkingTree(index, focusCatalog);
  }

  const hRoot = hierarchy<WorkingNode>(workingRoot, (d) => d.children);
  const descendants = hRoot.descendants();
  const visibleCount = descendants.length;
  const leafCount = Math.max(1, hRoot.leaves().length);
  let maxDepth = 0;
  for (const d of descendants) {
    if (d.depth > maxDepth) maxDepth = d.depth;
  }

  // Fan canopy across an upward arc (-77° to +77° for dense trees, tighter for small saplings).
  const halfArcDeg = visibleCount <= 16 ? 64 : visibleCount <= 60 ? 72 : 77;
  const halfArc = (halfArcDeg * Math.PI) / 180;

  const layoutEngine = tree<WorkingNode>()
    .size([2 * halfArc, 1])
    .separation((a, b) => {
      const sameParent = a.parent === b.parent;
      const activityPad = a.data.catalog.points > 0 || b.data.catalog.points > 0 ? 0.24 : 0;
      const clusterPad = a.data.hiddenChildren > 0 || b.data.hiddenChildren > 0 ? 0.16 : 0;
      const base = (sameParent ? 1.0 : 1.75) + activityPad + clusterPad;
      return base / Math.max(1, a.depth * 0.55);
    });

  const positioned = layoutEngine(hRoot);
  const positionedNodes = positioned.descendants();

  // Scale radial geometry generously with leaf count so even uncapped 10,000-node trees stay well-spaced.
  const trunkHeight = Math.min(180, Math.max(108, 105 + Math.log1p(visibleCount) * 10));
  const polarOriginY = -trunkHeight * 0.34;
  const perLeafArc = leafCount > 2000 ? 11 : 15.5;
  const desiredOuterArc = Math.max(430, leafCount * perLeafArc);
  const outerRadius = Math.min(16000, Math.max(280, desiredOuterArc / (2 * halfArc)));
  const boughRadius = Math.max(132, Math.min(920, outerRadius * (maxDepth <= 1 ? 0.62 : 0.34)));

  const depthRadius = (depth: number): number => {
    if (depth === 0) return 0;
    if (maxDepth <= 1) return boughRadius;
    const t = (depth - 1) / (maxDepth - 1);
    const curved = t ** 0.92;
    return boughRadius + curved * (outerRadius - boughRadius);
  };

  // Shrink angular jitter gently when dense so sibling branches never cross.
  const angularJitterScale =
    visibleCount > 1500 ? 0.004 : visibleCount > 250 ? 0.012 : visibleCount > 60 ? 0.025 : 0.04;
  const radialJitterScale = visibleCount > 1500 ? 0.025 : visibleCount > 250 ? 0.045 : 0.075;

  const coordById = new Map<string, { x: number; y: number; alpha: number }>();
  const singleChildOnly = positioned.children?.length === 1;

  for (const hNode of positionedNodes) {
    const id = hNode.data.catalog.id;
    if (hNode.depth === 0) {
      coordById.set(id, { x: 0, y: 0, alpha: -Math.PI / 2 });
      continue;
    }

    const rawAngle = singleChildOnly && hNode.depth === 1 ? halfArc : hNode.x;
    const jAng = seededJitter(id, 17) * angularJitterScale;
    const jRad = seededJitter(id, 53) * radialJitterScale;

    const maxAllowed = (80 * Math.PI) / 180;
    const relAngle = Math.max(-maxAllowed, Math.min(maxAllowed, rawAngle - halfArc + jAng));
    const alpha = -Math.PI / 2 + relAngle;

    const baseR = depthRadius(hNode.depth);
    const r = baseR * (1 + jRad);

    const x = r * Math.cos(alpha);
    const y = polarOriginY + r * Math.sin(alpha);
    coordById.set(id, { x, y, alpha });
  }

  const edges: LayoutEdge[] = [];
  const focusId = focusCatalog.id;
  const arrivalAngleById = new Map<string, number>([[focusId, -Math.PI / 2]]);
  const outgoingTangentById = new Map<string, { tx: number; ty: number }>([[focusId, { tx: 0, ty: -1 }]]);

  // Process in depth order so every parent's outgoing tangent is known before computing children.
  const sortedByDepth = [...positionedNodes].sort((a, b) => a.depth - b.depth);

  for (const hNode of sortedByDepth) {
    if (!hNode.parent) continue;
    const parentId = hNode.parent.data.catalog.id;
    const targetCat = hNode.data.catalog;
    const targetId = targetCat.id;
    const pCoord = coordById.get(parentId);
    const cCoord = coordById.get(targetId);
    if (!pCoord || !cCoord) continue;

    const x1 = pCoord.x;
    const y1 = pCoord.y;
    const x2 = cCoord.x;
    const y2 = cCoord.y;
    const dx = x2 - x1;
    const dy = y2 - y1;
    const dist = Math.hypot(dx, dy) || 1;

    let cx1: number;
    let cy1: number;
    let cx2: number;
    let cy2: number;

    if (hNode.depth === 1) {
      cx1 = 0;
      cy1 = -trunkHeight * 0.86;
      const sway = seededJitter(targetId, 97) * 14;
      cx2 = x2 * 0.42 + sway;
      cy2 = Math.min(-trunkHeight * 0.9, y2 + Math.abs(y1 - y2) * 0.24);
    } else {
      const pTan = outgoingTangentById.get(parentId) ?? { tx: dx / dist, ty: dy / dist };
      const sway = seededJitter(targetId, 131) * Math.min(18, dist * 0.08);
      const perpX = -dy / dist;
      const perpY = dx / dist;

      cx1 = x1 + pTan.tx * dist * 0.42 + perpX * sway * 0.35;
      cy1 = y1 + pTan.ty * dist * 0.42 + perpY * sway * 0.35;

      cx2 = x1 + dx * 0.66 + perpX * sway;
      cy2 = y1 + dy * 0.72 + perpY * sway - Math.min(12, dist * 0.05);
    }

    const endDx = x2 - cx2;
    const endDy = y2 - cy2;
    const endLen = Math.hypot(endDx, endDy) || 1;
    const arrivalAngle = Math.atan2(endDy, endDx);
    arrivalAngleById.set(targetId, arrivalAngle);
    outgoingTangentById.set(targetId, { tx: endDx / endLen, ty: endDy / endLen });

    const { start: widthStart, end: widthEnd } = edgeStrokeWidths(hNode.depth, targetCat.points);

    edges.push({
      id: `${parentId}->${targetId}`,
      sourceId: parentId,
      targetId,
      category: targetCat.category,
      x1,
      y1,
      cx1,
      cy1,
      cx2,
      cy2,
      x2,
      y2,
      minX: Math.min(x1, cx1, cx2, x2),
      maxX: Math.max(x1, cx1, cx2, x2),
      minY: Math.min(y1, cy1, cy2, y2),
      maxY: Math.max(y1, cy1, cy2, y2),
      widthStart,
      widthEnd,
      width: (widthStart + widthEnd) * 0.5,
      isLit: targetCat.isLit,
      hasVerified: targetCat.hasVerified,
      depth: hNode.depth,
      points: targetCat.points,
    });
  }

  const nodes: LayoutNode[] = [];
  const byId = new Map<string, LayoutNode>();
  const byTagId = new Map<number, LayoutNode>();
  const byCategory = new Map<string, LayoutNode>();

  let minX = Number.POSITIVE_INFINITY;
  let maxX = Number.NEGATIVE_INFINITY;
  let minY = Number.POSITIVE_INFINITY;
  let maxY = Number.NEGATIVE_INFINITY;
  let litNodeCount = 0;

  for (const hNode of positionedNodes) {
    const cat = hNode.data.catalog;
    const coord = coordById.get(cat.id);
    if (!coord) continue;

    const hiddenChildren = hNode.data.hiddenChildren;
    const isCluster = hiddenChildren > 0;
    const radius = computeLeafRadius(cat, hNode.depth, isCluster);
    if (cat.isLit && hNode.depth > 0) litNodeCount += 1;

    const layoutNode: LayoutNode = {
      id: cat.id,
      kind: cat.kind,
      tagId: cat.tagId,
      category: cat.category,
      name: cat.name,
      path: cat.path,
      pathSegments: cat.pathSegments,
      x: coord.x,
      y: coord.y,
      depth: hNode.depth,
      catalogDepth: cat.depth,
      angle: arrivalAngleById.get(cat.id) ?? coord.alpha,
      radius,
      points: cat.points,
      verifiedPoints: cat.verifiedPoints,
      selfVerifiedPoints: cat.selfVerifiedPoints,
      unverifiedPoints: cat.unverifiedPoints,
      completedTasks: cat.completedTasks,
      verifiedCompletions: cat.verifiedCompletions,
      activeTasks: cat.activeTasks,
      lastCompletedAt: cat.lastCompletedAt,
      recency: cat.recency,
      isLit: cat.isLit,
      hasVerified: cat.hasVerified,
      isLeaf: !hNode.children || hNode.children.length === 0,
      parentId: hNode.parent ? hNode.parent.data.catalog.id : null,
      ancestorIds: cat.ancestorIds,
      directChildCount: cat.childIds.length,
      totalDescendantCount: cat.descendantCount,
      litDescendantCount: cat.litDescendantCount,
      hiddenChildren,
      isCluster,
    };

    nodes.push(layoutNode);
    byId.set(layoutNode.id, layoutNode);
    if (layoutNode.tagId !== null && !byTagId.has(layoutNode.tagId)) {
      byTagId.set(layoutNode.tagId, layoutNode);
    }
    if (layoutNode.kind === "category" && !byCategory.has(layoutNode.category)) {
      byCategory.set(layoutNode.category, layoutNode);
    }

    const pad = radius + 28;
    if (layoutNode.x - pad < minX) minX = layoutNode.x - pad;
    if (layoutNode.x + pad > maxX) maxX = layoutNode.x + pad;
    if (layoutNode.y - pad < minY) minY = layoutNode.y - pad;
    if (layoutNode.y + pad > maxY) maxY = layoutNode.y + pad;
  }

  minX = Math.min(minX, -110);
  maxX = Math.max(maxX, 110);
  minY = Math.min(minY, -trunkHeight - 60);
  maxY = Math.max(maxY, 54);

  const focusNode = byId.get(focusId) ?? nodes[0];
  if (!focusNode) {
    throw new Error("SoulTreeLayout produced no focus node");
  }

  return {
    mode,
    focusRootId: focusId,
    focusNode,
    nodes,
    edges,
    byId,
    byTagId,
    byCategory,
    bounds: {
      minX,
      maxX,
      minY,
      maxY,
      width: Math.max(1, maxX - minX),
      height: Math.max(1, maxY - minY),
    },
    maxDepth,
    totalCatalogNodes: index.totalCatalogNodes,
    scopeCatalogNodes,
    collapsedNodeCount: Math.max(0, scopeCatalogNodes - nodes.length),
    litNodeCount,
    crownY: -trunkHeight * 0.86,
  };
}
