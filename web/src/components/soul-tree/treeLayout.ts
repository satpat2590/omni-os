import { hierarchy, tree } from "d3-hierarchy";
import type { SkillTree, SkillTreeNode } from "../../api/client";
import { recencyTier } from "../../theme/domains";

export type TreeMode = "living" | "full";
export type TreeNodeKind = "root" | "category" | "tag";
export type RecencyTier = "hot" | "warm" | "calm" | "none";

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
  depth: number;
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
  ancestorIds: string[];
  /** Count of pruned descendants in living mode (0 in full mode). */
  hiddenChildren: number;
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
  nodes: LayoutNode[];
  edges: LayoutEdge[];
  byId: Map<string, LayoutNode>;
  byTagId: Map<number, LayoutNode>;
  byCategory: Map<string, LayoutNode>;
  bounds: TreeBounds;
  maxDepth: number;
  totalCatalogNodes: number;
  litNodeCount: number;
  crownY: number;
}

interface RawNode {
  id: string;
  kind: TreeNodeKind;
  tagId: number | null;
  category: string;
  name: string;
  path: string;
  pathSegments: string[];
  points: number;
  verifiedPoints: number;
  selfVerifiedPoints: number;
  unverifiedPoints: number;
  completedTasks: number;
  verifiedCompletions: number;
  activeTasks: number;
  lastCompletedAt: string | null;
  subtreeActive: boolean;
  hiddenChildren: number;
  children: RawNode[];
}

const LIVING_BUD_LIMIT_L1 = 3;
const LIVING_BUD_LIMIT_DEEP = 2;

/** Deterministic FNV-1a 32-bit hash returning a stable float in [-1, 1]. */
export function seededJitter(key: string, salt = 0): number {
  let h = (2166136261 ^ salt) >>> 0;
  for (let i = 0; i < key.length; i += 1) {
    h ^= key.charCodeAt(i);
    h = Math.imul(h, 16777619) >>> 0;
  }
  return (h / 0xffffffff) * 2 - 1;
}

function normalizeCategory(category: string | null | undefined, fallback: string): string {
  const raw = (category ?? fallback).trim().toLowerCase();
  return raw || "unclassified";
}

function safePoints(n: number | null | undefined): number {
  const val = Number(n ?? 0);
  return Number.isFinite(val) && val > 0 ? val : 0;
}

function safeCount(n: number | null | undefined): number {
  const val = Number(n ?? 0);
  return Number.isFinite(val) && val > 0 ? Math.floor(val) : 0;
}

function buildRawTree(treeData: SkillTree): { root: RawNode; totalCatalogNodes: number } {
  let totalCatalogNodes = 1;
  const seenIds = new Set<string>(["root"]);

  const uniqueId = (base: string): string => {
    if (!seenIds.has(base)) {
      seenIds.add(base);
      return base;
    }
    let idx = 2;
    while (seenIds.has(`${base}#${idx}`)) idx += 1;
    const next = `${base}#${idx}`;
    seenIds.add(next);
    return next;
  };

  const convertNode = (
    src: SkillTreeNode,
    parentCategory: string,
    parentSegments: string[],
    depth: number,
  ): RawNode => {
    totalCatalogNodes += 1;
    const category =
      depth === 1
        ? normalizeCategory(src.category, src.name)
        : normalizeCategory(src.category, parentCategory);
    const kind: TreeNodeKind = depth === 1 && src.tag_id === null ? "category" : "tag";
    const segments = [...parentSegments, src.name];
    const path = src.path && src.path.trim().length > 0 ? src.path : segments.join(" / ");
    const baseId =
      kind === "category"
        ? `cat:${category}`
        : src.tag_id !== null
          ? `tag:${src.tag_id}`
          : `node:${category}:${segments.join("/")}`;
    const id = uniqueId(baseId);

    const points = safePoints(src.points);
    const verifiedPoints = safePoints(src.verified_points);
    const selfVerifiedPoints = safePoints(src.self_verified_points);
    const unverifiedPoints = safePoints(src.unverified_points);
    const completedTasks = safeCount(src.completed_tasks);
    const verifiedCompletions = safeCount(src.verified_completions);
    const activeTasks = safeCount(src.active_tasks);

    const children = (src.children ?? []).map((child) => convertNode(child, category, segments, depth + 1));
    const selfActive = points > 0 || activeTasks > 0;
    const subtreeActive = selfActive || children.some((c) => c.subtreeActive);

    return {
      id,
      kind,
      tagId: src.tag_id ?? null,
      category,
      name: src.name,
      path,
      pathSegments: segments,
      points,
      verifiedPoints,
      selfVerifiedPoints,
      unverifiedPoints,
      completedTasks,
      verifiedCompletions,
      activeTasks,
      lastCompletedAt: src.last_completed_at ?? null,
      subtreeActive,
      hiddenChildren: 0,
      children,
    };
  };

  const l1Children = (treeData.children ?? [])
    .filter((child) => (child.category ?? child.name).trim().toLowerCase() !== "errand")
    .map((child) => convertNode(child, "unclassified", [], 1));
  const rootPoints = safePoints(treeData.points);
  const rootActiveTasks = safeCount(treeData.active_tasks);
  const root: RawNode = {
    id: "root",
    kind: "root",
    tagId: null,
    category: "root",
    name: treeData.name || "Atma Heart",
    path: treeData.name || "Atma Heart",
    pathSegments: [],
    points: rootPoints,
    verifiedPoints: safePoints(treeData.verified_points),
    selfVerifiedPoints: safePoints(treeData.self_verified_points),
    unverifiedPoints: safePoints(treeData.unverified_points),
    completedTasks: safeCount(treeData.completed_tasks),
    verifiedCompletions: safeCount(treeData.verified_completions),
    activeTasks: rootActiveTasks,
    lastCompletedAt: treeData.last_completed_at ?? null,
    subtreeActive: rootPoints > 0 || rootActiveTasks > 0 || l1Children.some((c) => c.subtreeActive),
    hiddenChildren: 0,
    children: l1Children,
  };

  return { root, totalCatalogNodes };
}

function countDescendants(node: RawNode): number {
  let count = 0;
  for (const child of node.children) {
    count += 1 + countDescendants(child);
  }
  return count;
}

function pruneForLiving(node: RawNode, depth: number, treeHasAnyActivity: boolean): RawNode {
  if (depth === 0) {
    // Always keep all L1 domain boughs so the tree keeps its major limbs even when dormant.
    return {
      ...node,
      children: node.children.map((child) => pruneForLiving(child, 1, treeHasAnyActivity)),
    };
  }

  const activeChildren: RawNode[] = [];
  const dormantChildren: RawNode[] = [];

  for (const child of node.children) {
    if (child.subtreeActive) {
      activeChildren.push(child);
    } else {
      dormantChildren.push(child);
    }
  }

  // Keep immediate dormant frontier buds on L1 boughs (always, so empty/dormant trees form an inviting sapling)
  // and on active deeper branches (so the user sees growth frontiers without hairball noise).
  const allowBuds = depth === 1 || node.subtreeActive || !treeHasAnyActivity;
  const budLimit = depth === 1 ? LIVING_BUD_LIMIT_L1 : LIVING_BUD_LIMIT_DEEP;
  const keptDormant = allowBuds ? dormantChildren.slice(0, budLimit) : [];
  const droppedDormant = allowBuds ? dormantChildren.slice(budLimit) : dormantChildren;

  let hiddenChildren = 0;
  for (const dropped of droppedDormant) {
    hiddenChildren += 1 + countDescendants(dropped);
  }

  const nextChildren: RawNode[] = [];
  for (const active of activeChildren) {
    nextChildren.push(pruneForLiving(active, depth + 1, treeHasAnyActivity));
  }
  for (const bud of keptDormant) {
    // Dormant frontier buds terminate without expanding their own dormant grandchildren.
    const budHidden = countDescendants(bud);
    nextChildren.push({
      ...bud,
      hiddenChildren: budHidden,
      children: [],
    });
  }

  return {
    ...node,
    hiddenChildren,
    children: nextChildren,
  };
}

function computeLeafRadius(node: RawNode, depth: number): number {
  if (depth === 0) return 15;
  if (node.points > 0) {
    const base = depth === 1 ? 7.6 : 5.2;
    return Math.min(16, base + Math.log1p(node.points) * 1.65);
  }
  if (node.activeTasks > 0) {
    return depth === 1 ? 6.4 : 4.8;
  }
  return depth === 1 ? 5.4 : 3.4;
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
 * - Root sits at (0, 0); the tree grows upward toward negative Y.
 * - Deterministic per-node organic jitter ensures natural hand-grown limbs that stay stable across renders.
 * - Scales cleanly from 1 node to 1,000+ nodes in O(N) time.
 */
export function buildSoulTreeLayout(
  treeData: SkillTree,
  mode: TreeMode = "living",
  nowMs = Date.now(),
): TreeLayout {
  const { root: rawRoot, totalCatalogNodes } = buildRawTree(treeData);
  const workingRoot = mode === "living" ? pruneForLiving(rawRoot, 0, rawRoot.subtreeActive) : rawRoot;

  const hRoot = hierarchy<RawNode>(workingRoot, (d) => d.children);
  const descendants = hRoot.descendants();
  const visibleCount = descendants.length;
  const leafCount = Math.max(1, hRoot.leaves().length);
  let maxDepth = 0;
  for (const d of descendants) {
    if (d.depth > maxDepth) maxDepth = d.depth;
  }

  // Fan canopy across an upward arc (-76° to +76° for dense trees, slightly tighter for small saplings).
  const halfArcDeg = visibleCount <= 16 ? 64 : visibleCount <= 60 ? 72 : 77;
  const halfArc = (halfArcDeg * Math.PI) / 180;

  const layoutEngine = tree<RawNode>()
    .size([2 * halfArc, 1])
    .separation((a, b) => {
      const sameParent = a.parent === b.parent;
      const activityPad = a.data.points > 0 || b.data.points > 0 ? 0.24 : 0;
      const base = (sameParent ? 1.0 : 1.75) + activityPad;
      return base / Math.max(1, a.depth * 0.55);
    });

  const positioned = layoutEngine(hRoot);
  const positionedNodes = positioned.descendants();

  // Compute generous radial geometry scaled to leaf density so 1,000+ nodes never collapse into a tight clump.
  const trunkHeight = Math.min(170, Math.max(108, 105 + Math.log1p(visibleCount) * 10));
  const polarOriginY = -trunkHeight * 0.34;
  const desiredOuterArc = Math.max(430, leafCount * 15.5);
  const outerRadius = Math.min(2300, Math.max(280, desiredOuterArc / (2 * halfArc)));
  const boughRadius = Math.max(132, outerRadius * (maxDepth <= 1 ? 0.62 : 0.34));

  // Precompute ring radius for each depth level.
  const depthRadius = (depth: number): number => {
    if (depth === 0) return 0;
    if (maxDepth <= 1) return boughRadius;
    const t = (depth - 1) / (maxDepth - 1);
    // Gentle ease-out so inner boughs have long majestic spans and outer twigs flare cleanly.
    const curved = t ** 0.92;
    return boughRadius + curved * (outerRadius - boughRadius);
  };

  // Shrink angular jitter gently when the canopy is dense so sibling branches never cross.
  const angularJitterScale = visibleCount > 250 ? 0.012 : visibleCount > 60 ? 0.025 : 0.04;
  const radialJitterScale = visibleCount > 250 ? 0.045 : 0.075;

  // Map hierarchy nodes to initial world positions.
  const coordById = new Map<string, { x: number; y: number; alpha: number }>();
  const singleChildOnly = positioned.children?.length === 1;

  for (const hNode of positionedNodes) {
    const id = hNode.data.id;
    if (hNode.depth === 0) {
      coordById.set(id, { x: 0, y: 0, alpha: -Math.PI / 2 });
      continue;
    }

    const rawAngle = singleChildOnly && hNode.depth === 1 ? halfArc : hNode.x;
    const jAng = seededJitter(id, 17) * angularJitterScale;
    const jRad = seededJitter(id, 53) * radialJitterScale;

    // Clamp angle safely inside the upward hemisphere (-80°..+80° from vertical).
    const maxAllowed = (80 * Math.PI) / 180;
    const relAngle = Math.max(-maxAllowed, Math.min(maxAllowed, rawAngle - halfArc + jAng));
    const alpha = -Math.PI / 2 + relAngle;

    const baseR = depthRadius(hNode.depth);
    const r = baseR * (1 + jRad);

    const x = r * Math.cos(alpha);
    const y = polarOriginY + r * Math.sin(alpha);
    coordById.set(id, { x, y, alpha });
  }

  // Build LayoutEdges with organic cubic Bézier control points and record arrival tangent per child.
  const edges: LayoutEdge[] = [];
  const arrivalAngleById = new Map<string, number>([["root", -Math.PI / 2]]);
  const outgoingTangentById = new Map<string, { tx: number; ty: number }>([["root", { tx: 0, ty: -1 }]]);

  // Process in BFS/depth order so every parent's outgoing tangent is known before computing its children's edges.
  const sortedByDepth = [...positionedNodes].sort((a, b) => a.depth - b.depth);

  for (const hNode of sortedByDepth) {
    if (!hNode.parent) continue;
    const parentId = hNode.parent.data.id;
    const targetId = hNode.data.id;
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
      // Unified living trunk rises straight up from the Atma Heart before gracefully forking into L1 domain boughs.
      cx1 = 0;
      cy1 = -trunkHeight * 0.86;
      const sway = seededJitter(targetId, 97) * 14;
      cx2 = x2 * 0.42 + sway;
      cy2 = Math.min(-trunkHeight * 0.9, y2 + Math.abs(y1 - y2) * 0.24);
    } else {
      // Exit smoothly tangent to the parent branch, then sweep organically upward toward the child leaf.
      const pTan = outgoingTangentById.get(parentId) ?? { tx: dx / dist, ty: dy / dist };
      const sway = seededJitter(targetId, 131) * Math.min(18, dist * 0.08);
      const perpX = -dy / dist;
      const perpY = dx / dist;

      cx1 = x1 + pTan.tx * dist * 0.42 + perpX * sway * 0.35;
      cy1 = y1 + pTan.ty * dist * 0.42 + perpY * sway * 0.35;

      // Approach child with subtle upward botanical arch.
      cx2 = x1 + dx * 0.66 + perpX * sway;
      cy2 = y1 + dy * 0.72 + perpY * sway - Math.min(12, dist * 0.05);
    }

    const endDx = x2 - cx2;
    const endDy = y2 - cy2;
    const endLen = Math.hypot(endDx, endDy) || 1;
    const arrivalAngle = Math.atan2(endDy, endDx);
    arrivalAngleById.set(targetId, arrivalAngle);
    outgoingTangentById.set(targetId, { tx: endDx / endLen, ty: endDy / endLen });

    const { start: widthStart, end: widthEnd } = edgeStrokeWidths(hNode.depth, hNode.data.points);
    const isLit = hNode.data.points > 0;
    const hasVerified = hNode.data.verifiedPoints > 0;

    edges.push({
      id: `${parentId}->${targetId}`,
      sourceId: parentId,
      targetId,
      category: hNode.data.category,
      x1,
      y1,
      cx1,
      cy1,
      cx2,
      cy2,
      x2,
      y2,
      widthStart,
      widthEnd,
      width: (widthStart + widthEnd) * 0.5,
      isLit,
      hasVerified,
      depth: hNode.depth,
      points: hNode.data.points,
    });
  }

  // Assemble LayoutNodes, lookup maps, and bounding box.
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
    const raw = hNode.data;
    const coord = coordById.get(raw.id);
    if (!coord) continue;

    const ancestorIds = hNode
      .ancestors()
      .slice(1)
      .map((a) => a.data.id);
    const radius = computeLeafRadius(raw, hNode.depth);
    const isLit = raw.points > 0;
    const hasVerified = raw.verifiedPoints > 0;
    if (isLit && hNode.depth > 0) litNodeCount += 1;

    const layoutNode: LayoutNode = {
      id: raw.id,
      kind: raw.kind,
      tagId: raw.tagId,
      category: raw.category,
      name: raw.name,
      path: raw.path,
      pathSegments: raw.pathSegments,
      x: coord.x,
      y: coord.y,
      depth: hNode.depth,
      angle: arrivalAngleById.get(raw.id) ?? coord.alpha,
      radius,
      points: raw.points,
      verifiedPoints: raw.verifiedPoints,
      selfVerifiedPoints: raw.selfVerifiedPoints,
      unverifiedPoints: raw.unverifiedPoints,
      completedTasks: raw.completedTasks,
      verifiedCompletions: raw.verifiedCompletions,
      activeTasks: raw.activeTasks,
      lastCompletedAt: raw.lastCompletedAt,
      recency: recencyTier(raw.lastCompletedAt, nowMs),
      isLit,
      hasVerified,
      isLeaf: !hNode.children || hNode.children.length === 0,
      parentId: hNode.parent ? hNode.parent.data.id : null,
      ancestorIds,
      hiddenChildren: raw.hiddenChildren,
    };

    nodes.push(layoutNode);
    byId.set(layoutNode.id, layoutNode);
    if (layoutNode.tagId !== null && !byTagId.has(layoutNode.tagId)) {
      byTagId.set(layoutNode.tagId, layoutNode);
    }
    if (layoutNode.kind === "category" && !byCategory.has(layoutNode.category)) {
      byCategory.set(layoutNode.category, layoutNode);
    }

    const pad = radius + 24;
    if (layoutNode.x - pad < minX) minX = layoutNode.x - pad;
    if (layoutNode.x + pad > maxX) maxX = layoutNode.x + pad;
    if (layoutNode.y - pad < minY) minY = layoutNode.y - pad;
    if (layoutNode.y + pad > maxY) maxY = layoutNode.y + pad;
  }

  // Include grounding roots below (0, 0) in bounds so the trunk base & Atma Aura have breathing room.
  minX = Math.min(minX, -110);
  maxX = Math.max(maxX, 110);
  minY = Math.min(minY, -trunkHeight - 60);
  maxY = Math.max(maxY, 54);

  return {
    mode,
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
    totalCatalogNodes,
    litNodeCount,
    crownY: -trunkHeight * 0.86,
  };
}
