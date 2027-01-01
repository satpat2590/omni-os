import type { SkillTree, SkillTreeNode } from "../../api/client";
import { recencyTier } from "../../theme/domains";

export type TreeNodeKind = "root" | "category" | "tag";
export type RecencyTier = "hot" | "warm" | "calm" | "none";

/** The other place a node belongs to, and what its check-ins gave there. */
export interface SecondHome {
  tagId: number | null;
  category: string;
  path: string[];
  points: number;
}

/** A node from another category whose second home is this one. Its points are already in this node's. */
export interface LinkedEntry {
  tagId: number;
  category: string;
  points: number;
  activeTasks: number;
  lastCompletedAt: string | null;
}

export interface CatalogNode {
  id: string;
  kind: TreeNodeKind;
  tagId: number | null;
  category: string;
  name: string;
  path: string;
  pathSegments: string[];
  depth: number;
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
  subtreeActive: boolean;
  parentId: string | null;
  childIds: string[];
  secondHome: SecondHome | null;
  linked: LinkedEntry[];
  /** Nearest parent first, ending with "root" (empty for root itself). */
  ancestorIds: string[];
  /** Total catalog descendants strictly below this node. */
  descendantCount: number;
  /** Total lit (points > 0) descendants strictly below this node. */
  litDescendantCount: number;
  nameLower: string;
  pathLower: string;
  categoryLower: string;
}

export interface SoulTreeIndex {
  rootId: "root";
  nodes: CatalogNode[];
  byId: Map<string, CatalogNode>;
  byTagId: Map<number, CatalogNode>;
  byCategory: Map<string, CatalogNode>;
  maxDepth: number;
  totalCatalogNodes: number;
  litNodeCount: number;
}

export interface SearchOptions {
  limit?: number;
  /** Optional subtree scope root whose descendants receive a gentle ranking boost. */
  scopeRootId?: string | null;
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

/**
 * Build a flat, pre-indexed representation of the entire Soul Tree once per SkillTree payload.
 * Shared across layout, search, CanopyList, NodeInspector, and CommandPalette so IDs never drift
 * and 10,000+ node search/navigation runs in ~1ms without recomputing d3-hierarchy layouts.
 */
export function buildSoulTreeIndex(treeData: SkillTree, nowMs = Date.now()): SoulTreeIndex {
  const nodes: CatalogNode[] = [];
  const byId = new Map<string, CatalogNode>();
  const byTagId = new Map<number, CatalogNode>();
  const byCategory = new Map<string, CatalogNode>();
  const seenIds = new Set<string>(["root"]);

  let maxDepth = 0;
  let litNodeCount = 0;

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

  const rootPoints = safePoints(treeData.points);
  const rootVerified = safePoints(treeData.verified_points);
  const rootActiveTasks = safeCount(treeData.active_tasks);
  const rootName = treeData.name || "Atma Heart";

  const rootNode: CatalogNode = {
    id: "root",
    kind: "root",
    tagId: null,
    category: "root",
    name: rootName,
    path: rootName,
    pathSegments: [],
    depth: 0,
    points: rootPoints,
    verifiedPoints: rootVerified,
    selfVerifiedPoints: safePoints(treeData.self_verified_points),
    unverifiedPoints: safePoints(treeData.unverified_points),
    completedTasks: safeCount(treeData.completed_tasks),
    verifiedCompletions: safeCount(treeData.verified_completions),
    activeTasks: rootActiveTasks,
    lastCompletedAt: treeData.last_completed_at ?? null,
    recency: recencyTier(treeData.last_completed_at ?? null, nowMs),
    isLit: rootPoints > 0,
    hasVerified: rootVerified > 0,
    subtreeActive: rootPoints > 0 || rootActiveTasks > 0,
    parentId: null,
    childIds: [],
    secondHome: null,
    linked: [],
    ancestorIds: [],
    descendantCount: 0,
    litDescendantCount: 0,
    nameLower: rootName.toLowerCase(),
    pathLower: rootName.toLowerCase(),
    categoryLower: "root",
  };

  nodes.push(rootNode);
  byId.set("root", rootNode);

  const visit = (
    src: SkillTreeNode,
    parent: CatalogNode,
    parentCategory: string,
    parentSegments: string[],
    depth: number,
  ): CatalogNode => {
    if (depth > maxDepth) maxDepth = depth;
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
        : src.tag_id !== null && src.tag_id !== undefined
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
    const isLit = points > 0;
    const hasVerified = verifiedPoints > 0;
    if (isLit) litNodeCount += 1;

    const catalogNode: CatalogNode = {
      id,
      kind,
      tagId: src.tag_id ?? null,
      category,
      name: src.name,
      path,
      pathSegments: segments,
      depth,
      points,
      verifiedPoints,
      selfVerifiedPoints,
      unverifiedPoints,
      completedTasks,
      verifiedCompletions,
      activeTasks,
      lastCompletedAt: src.last_completed_at ?? null,
      recency: recencyTier(src.last_completed_at ?? null, nowMs),
      isLit,
      hasVerified,
      subtreeActive: isLit || activeTasks > 0,
      parentId: parent.id,
      childIds: [],
      secondHome: src.second_home
        ? {
            tagId: src.second_home.tag_id,
            category: normalizeCategory(src.second_home.category, "unclassified"),
            path: src.second_home.path,
            points: safePoints(src.second_home.points),
          }
        : null,
      linked: (src.linked ?? []).map((entry) => ({
        tagId: entry.tag_id,
        category: normalizeCategory(entry.category, "unclassified"),
        points: safePoints(entry.points),
        activeTasks: safeCount(entry.active_tasks),
        lastCompletedAt: entry.last_completed_at ?? null,
      })),
      ancestorIds: [parent.id, ...parent.ancestorIds],
      descendantCount: 0,
      litDescendantCount: 0,
      nameLower: src.name.toLowerCase(),
      pathLower: path.toLowerCase(),
      categoryLower: category,
    };

    nodes.push(catalogNode);
    byId.set(id, catalogNode);
    if (catalogNode.tagId !== null && !byTagId.has(catalogNode.tagId)) {
      byTagId.set(catalogNode.tagId, catalogNode);
    }
    if (catalogNode.kind === "category" && !byCategory.has(catalogNode.category)) {
      byCategory.set(catalogNode.category, catalogNode);
    }

    let descCount = 0;
    let litDescCount = 0;
    let anyChildActive = false;

    for (const childSrc of src.children ?? []) {
      const childNode = visit(childSrc, catalogNode, category, segments, depth + 1);
      catalogNode.childIds.push(childNode.id);
      descCount += 1 + childNode.descendantCount;
      litDescCount += (childNode.isLit ? 1 : 0) + childNode.litDescendantCount;
      if (childNode.subtreeActive) anyChildActive = true;
    }

    catalogNode.descendantCount = descCount;
    catalogNode.litDescendantCount = litDescCount;
    if (anyChildActive) catalogNode.subtreeActive = true;

    return catalogNode;
  };

  let rootDescCount = 0;
  let rootLitDescCount = 0;
  let anyL1Active = false;

  for (const childSrc of treeData.children ?? []) {
    if ((childSrc.category ?? childSrc.name).trim().toLowerCase() === "errand") continue;
    const l1 = visit(childSrc, rootNode, "unclassified", [], 1);
    rootNode.childIds.push(l1.id);
    rootDescCount += 1 + l1.descendantCount;
    rootLitDescCount += (l1.isLit ? 1 : 0) + l1.litDescendantCount;
    if (l1.subtreeActive) anyL1Active = true;
  }

  rootNode.descendantCount = rootDescCount;
  rootNode.litDescendantCount = rootLitDescCount;
  if (anyL1Active) rootNode.subtreeActive = true;

  return {
    rootId: "root",
    nodes,
    byId,
    byTagId,
    byCategory,
    maxDepth,
    totalCatalogNodes: nodes.length,
    litNodeCount,
  };
}

/** Return the ancestry chain from global root down to `nodeId` inclusive. */
export function getAncestryTrail(index: SoulTreeIndex, nodeId: string): CatalogNode[] {
  const target = index.byId.get(nodeId);
  if (!target) return [];
  const trail: CatalogNode[] = [];
  for (let i = target.ancestorIds.length - 1; i >= 0; i -= 1) {
    const ancId = target.ancestorIds[i];
    const anc = ancId ? index.byId.get(ancId) : undefined;
    if (anc) trail.push(anc);
  }
  trail.push(target);
  return trail;
}

/** Return sibling nodes of `nodeId`, sorted by activity/points then name. */
export function getSiblings(index: SoulTreeIndex, nodeId: string): CatalogNode[] {
  const target = index.byId.get(nodeId);
  if (!target?.parentId) return [];
  const parent = index.byId.get(target.parentId);
  if (!parent) return [];
  return parent.childIds
    .map((id) => index.byId.get(id))
    .filter((n): n is CatalogNode => Boolean(n))
    .sort((a, b) => {
      if (b.points !== a.points) return b.points - a.points;
      if (b.activeTasks !== a.activeTasks) return b.activeTasks - a.activeTasks;
      return a.name.localeCompare(b.name);
    });
}

/** Check whether `node` is equal to or a descendant of `ancestorId`. */
export function isWithinSubtree(node: CatalogNode, ancestorId: string): boolean {
  if (ancestorId === "root") return true;
  return node.id === ancestorId || node.ancestorIds.includes(ancestorId);
}

/**
 * Fast, allocation-light search across 10,000+ catalog nodes.
 * Supports multi-token queries (e.g. "mental japanese") and ranks exact/prefix/name matches first.
 */
export function searchSoulTreeIndex(
  index: SoulTreeIndex,
  query: string,
  options: SearchOptions = {},
): CatalogNode[] {
  const normalized = query.trim().toLowerCase();
  if (!normalized) return [];

  const limit = options.limit ?? 10;
  const scopeRootId = options.scopeRootId && options.scopeRootId !== "root" ? options.scopeRootId : null;
  const tokens = normalized.split(/\s+/).filter(Boolean);
  const singleToken = tokens.length === 1;

  const scored: Array<{ node: CatalogNode; score: number }> = [];

  for (let i = 1; i < index.nodes.length; i += 1) {
    const node = index.nodes[i];
    if (!node) continue;

    let matchScore = 0;
    if (singleToken) {
      const q = normalized;
      if (node.nameLower === q) {
        matchScore = 1000;
      } else if (node.nameLower.startsWith(q)) {
        matchScore = 700;
      } else {
        const nameIdx = node.nameLower.indexOf(q);
        if (nameIdx !== -1) {
          const atWord = nameIdx > 0 && /[\s/\-_]/.test(node.nameLower.charAt(nameIdx - 1));
          matchScore = atWord ? 520 : 400;
        } else if (node.pathLower.includes(q) || node.categoryLower.includes(q)) {
          matchScore = 220;
        }
      }
    } else {
      let allMatch = true;
      let nameHits = 0;
      for (const tok of tokens) {
        if (node.nameLower.includes(tok)) {
          nameHits += 1;
        } else if (!node.pathLower.includes(tok) && !node.categoryLower.includes(tok)) {
          allMatch = false;
          break;
        }
      }
      if (allMatch) {
        matchScore = 240 + nameHits * 160;
        if (node.nameLower.startsWith(tokens[0] ?? "")) matchScore += 120;
      }
    }

    if (matchScore === 0) continue;

    if (scopeRootId && isWithinSubtree(node, scopeRootId)) {
      matchScore += 90;
    }
    if (node.isLit) matchScore += 35;
    if (node.activeTasks > 0) matchScore += 20;

    scored.push({ node, score: matchScore });
  }

  scored.sort((a, b) => {
    if (b.score !== a.score) return b.score - a.score;
    if (b.node.points !== a.node.points) return b.node.points - a.node.points;
    if (a.node.depth !== b.node.depth) return a.node.depth - b.node.depth;
    return a.node.name.localeCompare(b.node.name);
  });

  return scored.slice(0, limit).map((entry) => entry.node);
}

/** Format a compact count for cluster badges (e.g. 1240 -> "1.2k"). */
export function formatCompactCount(count: number): string {
  if (count >= 10_000) return `${Math.round(count / 1000)}k`;
  if (count >= 1_000) return `${(count / 1000).toFixed(1).replace(/\.0$/, "")}k`;
  return String(count);
}

/** Shared recency formatter used across TreeCanvas, CanopyList, and NodeInspector. */
export function formatRecency(
  iso: string | null | undefined,
  style: "long" | "medium" | "short" = "long",
  nowMs = Date.now(),
): string {
  if (!iso) {
    return style === "long" ? "Awaiting first spark" : style === "medium" ? "Dormant" : "";
  }
  const ts = Date.parse(iso);
  if (Number.isNaN(ts)) {
    return style === "long" ? "Awaiting first spark" : style === "medium" ? "Dormant" : "";
  }
  const diffMs = Math.max(0, nowMs - ts);
  const diffHours = Math.floor(diffMs / 3_600_000);
  const diffDays = Math.floor(diffMs / 86_400_000);

  if (style === "short") {
    if (diffDays <= 0) return "today";
    if (diffDays === 1) return "1d ago";
    if (diffDays < 30) return `${diffDays}d ago`;
    return `${Math.floor(diffDays / 30)}mo ago`;
  }

  if (style === "medium") {
    if (diffDays <= 0) return "Practiced today";
    if (diffDays === 1) return "Practiced yesterday";
    if (diffDays < 30) return `Practiced ${diffDays}d ago`;
    return `Practiced ${Math.floor(diffDays / 30)}mo ago`;
  }

  if (diffHours < 1) return "Practiced just now";
  if (diffHours < 24) return `Practiced ${diffHours}h ago`;
  if (diffDays === 1) return "Practiced yesterday";
  if (diffDays < 30) return `Practiced ${diffDays} days ago`;
  const months = Math.floor(diffDays / 30);
  return months === 1 ? "Practiced 1 month ago" : `Practiced ${months} months ago`;
}

/** The nodes this one is joined to across categories: its second home, and the nodes linked to it. */
export function linkedNodeIds(index: SoulTreeIndex, nodeId: string | null): string[] {
  const node = nodeId ? index.byId.get(nodeId) : undefined;
  if (!node) return [];
  const tagIds = [node.secondHome?.tagId, ...node.linked.map((entry) => entry.tagId)];
  return tagIds.flatMap((tagId) => {
    const found = tagId == null ? undefined : index.byTagId.get(tagId);
    return found ? [found.id] : [];
  });
}
