import { type Quadtree, type QuadtreeInternalNode, type QuadtreeLeaf, quadtree } from "d3-quadtree";
import { select } from "d3-selection";
import { type D3ZoomEvent, type ZoomBehavior, type ZoomTransform, zoom, zoomIdentity } from "d3-zoom";
import { forwardRef, useCallback, useEffect, useImperativeHandle, useMemo, useRef, useState } from "react";
import type { SoulTreePulse } from "../../screens/SoulTree";
import { type AtmaAura, type DomainPalette, domainPalette } from "../../theme/domains";
import { formatCompactCount, formatRecency } from "./treeIndex";
import {
  type CrownSpark,
  type LayoutEdge,
  type LayoutNode,
  seededJitter,
  type TreeLayout,
} from "./treeLayout";

export interface TreeCanvasHandle {
  zoomIn: () => void;
  zoomOut: () => void;
  fitView: (animate?: boolean) => void;
  zoomToNode: (nodeId: string) => void;
}

export interface TreeCanvasProps {
  layout: TreeLayout;
  aura: AtmaAura;
  theme: "dark" | "light";
  selectedNodeId: string | null;
  onSelectNode: (node: LayoutNode | null) => void;
  onDrillDown?: (nodeId: string) => void;
  onStepUp?: () => void;
  pulseSignal?: SoulTreePulse | null;
  dharmaDocked?: boolean;
  inspectorOpen?: boolean;
}

interface CameraAnim {
  from: ZoomTransform;
  to: ZoomTransform;
  startMs: number;
  durationMs: number;
}

interface ActivePulse {
  id: number;
  startMs: number;
  durationMs: number;
  targets: LayoutNode[];
  pathEdges: LayoutEdge[];
}

interface AmbientMote {
  nx: number;
  ny: number;
  speed: number;
  size: number;
  phase: number;
  colorIndex: number;
}

interface HoverState {
  node: LayoutNode;
  screenX: number;
  screenY: number;
}

interface LabelRect {
  x: number;
  y: number;
  w: number;
  h: number;
}

const GLOW_SPRITE_SIZE = 64;
const FOLIAGE_SPRITE_SIZE = 96;
const PULSE_DURATION_MS = 2200;
const MINIMAP_W = 148;
const MINIMAP_H = 104;
const spriteCache = new Map<string, HTMLCanvasElement>();
const foliageSpriteCache = new Map<string, HTMLCanvasElement>();
const textWidthCache = new Map<string, number>();

const AMBIENT_MOTES: AmbientMote[] = Array.from({ length: 28 }, (_, i) => ({
  nx: (seededJitter(`mote-x-${i}`, 11) + 1) * 0.5,
  ny: (seededJitter(`mote-y-${i}`, 29) + 1) * 0.5,
  speed: 0.008 + (seededJitter(`mote-s-${i}`, 43) + 1) * 0.5 * 0.014,
  size: 1.1 + (seededJitter(`mote-r-${i}`, 67) + 1) * 0.5 * 1.9,
  phase: (seededJitter(`mote-p-${i}`, 89) + 1) * Math.PI,
  colorIndex: i % 3,
}));

function getGlowSprite(
  palette: DomainPalette,
  theme: "dark" | "light",
  verified: boolean,
): HTMLCanvasElement | null {
  const key = `${palette.key}:${theme}:${verified ? "v" : "u"}`;
  const cached = spriteCache.get(key);
  if (cached) return cached;
  if (typeof document === "undefined") return null;

  const canvas = document.createElement("canvas");
  canvas.width = GLOW_SPRITE_SIZE;
  canvas.height = GLOW_SPRITE_SIZE;
  const ctx = canvas.getContext("2d");
  if (!ctx) return null;

  const half = GLOW_SPRITE_SIZE / 2;
  const [r, g, b] = palette.rgb;
  const [cr, cg, cb] = palette.coreRgb;
  const grad = ctx.createRadialGradient(half, half, 0, half, half, half);

  if (theme === "dark") {
    grad.addColorStop(0, `rgba(${cr}, ${cg}, ${cb}, ${verified ? 0.95 : 0.72})`);
    grad.addColorStop(0.24, `rgba(${r}, ${g}, ${b}, ${verified ? 0.62 : 0.44})`);
    grad.addColorStop(0.58, `rgba(${r}, ${g}, ${b}, ${verified ? 0.2 : 0.13})`);
    grad.addColorStop(1, `rgba(${r}, ${g}, ${b}, 0)`);
  } else {
    grad.addColorStop(0, `rgba(${r}, ${g}, ${b}, ${verified ? 0.42 : 0.28})`);
    grad.addColorStop(0.45, `rgba(${r}, ${g}, ${b}, ${verified ? 0.18 : 0.12})`);
    grad.addColorStop(1, `rgba(${r}, ${g}, ${b}, 0)`);
  }

  ctx.fillStyle = grad;
  ctx.fillRect(0, 0, GLOW_SPRITE_SIZE, GLOW_SPRITE_SIZE);
  spriteCache.set(key, canvas);
  return canvas;
}

function getFoliageSprite(
  palette: DomainPalette,
  theme: "dark" | "light",
  isLit: boolean,
): HTMLCanvasElement | null {
  const key = `${palette.key}:${theme}:${isLit ? "lit" : "dormant"}`;
  const cached = foliageSpriteCache.get(key);
  if (cached) return cached;
  if (typeof document === "undefined") return null;

  const canvas = document.createElement("canvas");
  canvas.width = FOLIAGE_SPRITE_SIZE;
  canvas.height = FOLIAGE_SPRITE_SIZE;
  const ctx = canvas.getContext("2d");
  if (!ctx) return null;

  const half = FOLIAGE_SPRITE_SIZE / 2;
  const [r, g, b] = palette.rgb;
  const [cr, cg, cb] = palette.coreRgb;
  const grad = ctx.createRadialGradient(half, half, 0, half, half, half);

  if (theme === "dark") {
    if (isLit) {
      grad.addColorStop(0, `rgba(${cr}, ${cg}, ${cb}, 0.28)`);
      grad.addColorStop(0.28, `rgba(${r}, ${g}, ${b}, 0.24)`);
      grad.addColorStop(0.58, `rgba(${r}, ${g}, ${b}, 0.11)`);
      grad.addColorStop(0.82, `rgba(${r}, ${g}, ${b}, 0.035)`);
      grad.addColorStop(1, `rgba(${r}, ${g}, ${b}, 0)`);
    } else {
      grad.addColorStop(0, `rgba(${r}, ${g}, ${b}, 0.12)`);
      grad.addColorStop(0.36, `rgba(${r}, ${g}, ${b}, 0.085)`);
      grad.addColorStop(0.7, `rgba(${r}, ${g}, ${b}, 0.03)`);
      grad.addColorStop(1, `rgba(${r}, ${g}, ${b}, 0)`);
    }
  } else if (isLit) {
    grad.addColorStop(0, `rgba(${r}, ${g}, ${b}, 0.19)`);
    grad.addColorStop(0.36, `rgba(${r}, ${g}, ${b}, 0.14)`);
    grad.addColorStop(0.72, `rgba(${r}, ${g}, ${b}, 0.055)`);
    grad.addColorStop(1, `rgba(${r}, ${g}, ${b}, 0)`);
  } else {
    grad.addColorStop(0, `rgba(${r}, ${g}, ${b}, 0.085)`);
    grad.addColorStop(0.5, `rgba(${r}, ${g}, ${b}, 0.045)`);
    grad.addColorStop(1, `rgba(${r}, ${g}, ${b}, 0)`);
  }

  ctx.fillStyle = grad;
  ctx.fillRect(0, 0, FOLIAGE_SPRITE_SIZE, FOLIAGE_SPRITE_SIZE);
  foliageSpriteCache.set(key, canvas);
  return canvas;
}

function clamp(v: number, min: number, max: number): number {
  return Math.max(min, Math.min(max, v));
}

function smoothstep(edge0: number, edge1: number, x: number): number {
  if (edge1 === edge0) return x >= edge1 ? 1 : 0;
  const t = clamp((x - edge0) / (edge1 - edge0), 0, 1);
  return t * t * (3 - 2 * t);
}

function measureTextCached(ctx: CanvasRenderingContext2D, font: string, text: string): number {
  const key = `${font}\0${text}`;
  const hit = textWidthCache.get(key);
  if (hit !== undefined) return hit;
  ctx.font = font;
  const width = ctx.measureText(text).width;
  if (textWidthCache.size > 4000) textWidthCache.clear();
  textWidthCache.set(key, width);
  return width;
}

function isQuadtreeLeaf(
  node: QuadtreeInternalNode<LayoutNode> | QuadtreeLeaf<LayoutNode>,
): node is QuadtreeLeaf<LayoutNode> {
  return !("length" in node);
}

/** O(log N + K) quadtree viewport frustum query so 10,000-node trees only draw visible nodes. */
function queryViewportNodes(
  qt: Quadtree<LayoutNode>,
  minX: number,
  minY: number,
  maxX: number,
  maxY: number,
  out: LayoutNode[],
): void {
  out.length = 0;
  qt.visit((node, x0, y0, x1, y1) => {
    if (x0 > maxX || x1 < minX || y0 > maxY || y1 < minY) {
      return true;
    }
    if (isQuadtreeLeaf(node)) {
      let leaf: QuadtreeLeaf<LayoutNode> | undefined = node;
      while (leaf) {
        const d = leaf.data;
        if (d.x >= minX && d.x <= maxX && d.y >= minY && d.y <= maxY) {
          out.push(d);
        }
        leaf = leaf.next;
      }
    }
    return false;
  });
}

function cubicPoint(edge: LayoutEdge, t: number): { x: number; y: number } {
  const u = 1 - t;
  const tt = t * t;
  const uu = u * u;
  const uuu = uu * u;
  const ttt = tt * t;
  return {
    x: uuu * edge.x1 + 3 * uu * t * edge.cx1 + 3 * u * tt * edge.cx2 + ttt * edge.x2,
    y: uuu * edge.y1 + 3 * uu * t * edge.cy1 + 3 * u * tt * edge.cy2 + ttt * edge.y2,
  };
}

function cubicTangent(edge: LayoutEdge, t: number): { dx: number; dy: number } {
  const u = 1 - t;
  const dx =
    3 * u * u * (edge.cx1 - edge.x1) + 6 * u * t * (edge.cx2 - edge.cx1) + 3 * t * t * (edge.x2 - edge.cx2);
  const dy =
    3 * u * u * (edge.cy1 - edge.y1) + 6 * u * t * (edge.cy2 - edge.cy1) + 3 * t * t * (edge.y2 - edge.cy2);
  return { dx, dy };
}

function drawTaperedBranch(
  ctx: CanvasRenderingContext2D,
  edge: LayoutEdge,
  fillStyle: string,
  steps = 10,
): void {
  const leftPts: Array<{ x: number; y: number }> = [];
  const rightPts: Array<{ x: number; y: number }> = [];

  for (let i = 0; i <= steps; i += 1) {
    const t = i / steps;
    const p = cubicPoint(edge, t);
    const tan = cubicTangent(edge, t);
    const len = Math.hypot(tan.dx, tan.dy) || 1;
    const nx = -tan.dy / len;
    const ny = tan.dx / len;
    const halfW = (edge.widthStart + (edge.widthEnd - edge.widthStart) * t ** 0.85) * 0.5;
    leftPts.push({ x: p.x + nx * halfW, y: p.y + ny * halfW });
    rightPts.push({ x: p.x - nx * halfW, y: p.y - ny * halfW });
  }

  const first = leftPts[0];
  if (!first) return;
  ctx.beginPath();
  ctx.moveTo(first.x, first.y);
  for (let i = 1; i < leftPts.length; i += 1) {
    const pt = leftPts[i];
    if (pt) ctx.lineTo(pt.x, pt.y);
  }
  for (let i = rightPts.length - 1; i >= 0; i -= 1) {
    const pt = rightPts[i];
    if (pt) ctx.lineTo(pt.x, pt.y);
  }
  ctx.closePath();
  ctx.fillStyle = fillStyle;
  ctx.fill();
}

function traceLeafPath(ctx: CanvasRenderingContext2D, length: number, halfWidth: number): void {
  const base = -length * 0.36;
  const tip = length * 0.64;
  const mid = length * 0.08;
  ctx.beginPath();
  ctx.moveTo(base, 0);
  ctx.quadraticCurveTo(mid, -halfWidth, tip, 0);
  ctx.quadraticCurveTo(mid, halfWidth, base, 0);
  ctx.closePath();
}

function drawVerifiedStar(ctx: CanvasRenderingContext2D, size: number, fillStyle: string): void {
  const inner = size * 0.26;
  ctx.beginPath();
  ctx.moveTo(0, -size);
  ctx.lineTo(inner, -inner);
  ctx.lineTo(size, 0);
  ctx.lineTo(inner, inner);
  ctx.lineTo(0, size);
  ctx.lineTo(-inner, inner);
  ctx.lineTo(-size, 0);
  ctx.lineTo(-inner, -inner);
  ctx.closePath();
  ctx.fillStyle = fillStyle;
  ctx.fill();
}

function rectsOverlap(a: LabelRect, b: LabelRect): boolean {
  return a.x < b.x + b.w && a.x + a.w > b.x && a.y < b.y + b.h && a.y + a.h > b.y;
}

function prefersReducedMotion(): boolean {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") return true;
  return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

/** Build a cached static silhouette thumbnail of the current layout for the overview minimap. */
function buildMinimapBackdrop(layout: TreeLayout, theme: "dark" | "light"): HTMLCanvasElement | null {
  if (typeof document === "undefined") return null;
  const off = document.createElement("canvas");
  off.width = MINIMAP_W * 2;
  off.height = MINIMAP_H * 2;
  const ctx = off.getContext("2d");
  if (!ctx) return null;

  ctx.scale(2, 2);
  const pad = 10;
  const availW = MINIMAP_W - pad * 2;
  const availH = MINIMAP_H - pad * 2;
  const s = Math.min(availW / layout.bounds.width, availH / layout.bounds.height);
  const cx = (layout.bounds.minX + layout.bounds.maxX) * 0.5;
  const cy = (layout.bounds.minY + layout.bounds.maxY) * 0.5;
  const ox = MINIMAP_W * 0.5 - cx * s;
  const oy = MINIMAP_H * 0.5 - cy * s;

  ctx.lineWidth = 0.8;
  const edgeLimit = layout.edges.length > 2500 ? 2 : 1;
  for (let i = 0; i < layout.edges.length; i += edgeLimit) {
    const edge = layout.edges[i];
    if (!edge) continue;
    if (edge.depth > 3 && !edge.isLit) continue;
    const pal = domainPalette(edge.category);
    ctx.strokeStyle = edge.isLit
      ? `${pal.base}77`
      : theme === "dark"
        ? "rgba(151, 156, 153, 0.22)"
        : "rgba(74, 80, 76, 0.2)";
    ctx.beginPath();
    ctx.moveTo(edge.x1 * s + ox, edge.y1 * s + oy);
    ctx.lineTo(edge.x2 * s + ox, edge.y2 * s + oy);
    ctx.stroke();
  }

  for (const node of layout.nodes) {
    const pal = domainPalette(node.category);
    const nx = node.x * s + ox;
    const ny = node.y * s + oy;
    const r = node.depth === 0 ? 3 : node.isLit ? 2 : node.isCluster ? 1.8 : 1.1;
    ctx.fillStyle =
      node.depth === 0
        ? theme === "dark"
          ? "#f1f2eb"
          : "#141614"
        : node.isLit || node.isCluster
          ? pal.base
          : theme === "dark"
            ? "rgba(151, 156, 153, 0.35)"
            : "rgba(74, 80, 76, 0.32)";
    ctx.beginPath();
    ctx.arc(nx, ny, r, 0, Math.PI * 2);
    ctx.fill();
  }

  return off;
}

export const TreeCanvas = forwardRef<TreeCanvasHandle, TreeCanvasProps>(function TreeCanvas(
  {
    layout,
    aura,
    theme,
    selectedNodeId,
    onSelectNode,
    onDrillDown,
    onStepUp,
    pulseSignal,
    dharmaDocked = false,
    inspectorOpen = false,
  },
  ref,
) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const minimapRef = useRef<HTMLCanvasElement | null>(null);
  const zoomBehaviorRef = useRef<ZoomBehavior<HTMLCanvasElement, unknown> | null>(null);
  const transformRef = useRef<ZoomTransform>(zoomIdentity);
  const animRef = useRef<CameraAnim | null>(null);
  const pulseRef = useRef<ActivePulse | null>(null);
  const lastPulseIdRef = useRef<number | null>(null);
  const sizeRef = useRef<{ width: number; height: number }>({ width: 960, height: 680 });
  const fitKRef = useRef<number>(1);
  const hoveredNodeRef = useRef<LayoutNode | null>(null);
  const pointerDownRef = useRef<{ x: number; y: number } | null>(null);
  const didInitialFitRef = useRef(false);
  const lastLayoutKeyRef = useRef(`${layout.mode}:${layout.focusRootId}`);
  const lastDockedRef = useRef<boolean>(dharmaDocked);
  const reducedMotionRef = useRef(prefersReducedMotion());
  const drawFrameRef = useRef<(nowMs: number) => void>(() => {});
  const visibleNodesScratchRef = useRef<LayoutNode[]>([]);

  const [hoverState, setHoverState] = useState<HoverState | null>(null);
  const [viewportSize, setViewportSize] = useState<{ width: number; height: number }>({
    width: 960,
    height: 680,
  });

  // O(log N) quadtree for both viewport frustum culling and instant pointer hit testing at 10k+ nodes.
  const hitIndex = useMemo(() => {
    return quadtree<LayoutNode>()
      .x((d) => d.x)
      .y((d) => d.y)
      .addAll(layout.nodes);
  }, [layout]);

  // Pre-resolved palette map per node/edge category avoids repeated normalization in tight loops.
  const paletteCache = useMemo(() => {
    const map = new Map<string, DomainPalette>();
    for (const node of layout.nodes) {
      if (!map.has(node.category)) {
        map.set(node.category, domainPalette(node.category));
      }
    }
    return map;
  }, [layout]);

  // Pre-sorted label priority list (L1 / direct children of focus root, clusters, lit branches, leaves).
  const labelOrder = useMemo(() => {
    return [...layout.nodes]
      .filter((n) => n.depth > 0)
      .sort((a, b) => {
        if (a.depth === 1 && b.depth !== 1) return -1;
        if (b.depth === 1 && a.depth !== 1) return 1;
        if (a.isLit !== b.isLit) return a.isLit ? -1 : 1;
        if (a.isCluster !== b.isCluster) return a.isCluster ? -1 : 1;
        if (a.points !== b.points) return b.points - a.points;
        if (a.totalDescendantCount !== b.totalDescendantCount) {
          return b.totalDescendantCount - a.totalDescendantCount;
        }
        return a.depth - b.depth;
      });
  }, [layout]);

  const edgeByTargetId = useMemo(() => {
    const map = new Map<string, LayoutEdge>();
    for (const edge of layout.edges) {
      map.set(edge.targetId, edge);
    }
    return map;
  }, [layout]);

  const directChildrenByParentId = useMemo(() => {
    const map = new Map<string, string[]>();
    for (const node of layout.nodes) {
      if (node.parentId) {
        let list = map.get(node.parentId);
        if (!list) {
          list = [];
          map.set(node.parentId, list);
        }
        list.push(node.id);
      }
      if (node.rosetteCenterId && node.rosetteCenterId !== node.parentId) {
        let list = map.get(node.rosetteCenterId);
        if (!list) {
          list = [];
          map.set(node.rosetteCenterId, list);
        }
        list.push(node.id);
      }
    }
    return map;
  }, [layout]);

  const minimapBackdrop = useMemo(() => {
    if (layout.nodes.length < 20) return null;
    return buildMinimapBackdrop(layout, theme);
  }, [layout, theme]);

  const scaleBounds = useMemo(() => {
    const maxSpan = Math.max(layout.bounds.width, layout.bounds.height);
    const minK = clamp(260 / Math.max(400, maxSpan), 0.04, 0.18);
    const maxK = clamp(maxSpan / 220, 5.5, 16);
    return { minK, maxK };
  }, [layout.bounds.height, layout.bounds.width]);

  const computeFitTransform = useCallback((): ZoomTransform => {
    const rect = containerRef.current?.getBoundingClientRect();
    const width = rect && rect.width > 0 ? rect.width : sizeRef.current.width;
    const height = rect && rect.height > 0 ? rect.height : sizeRef.current.height;
    const leftPad = 48;
    const rightPad = 36;
    const topPad = 112;
    const bottomPad = 76;
    const availW = Math.max(220, width - leftPad - rightPad);
    const availH = Math.max(220, height - topPad - bottomPad);

    const rawK = Math.min(availW / layout.bounds.width, availH / layout.bounds.height);
    const k = clamp(rawK, scaleBounds.minK, 1.55);
    const centerX = (layout.bounds.minX + layout.bounds.maxX) * 0.5;
    const centerY = (layout.bounds.minY + layout.bounds.maxY) * 0.5;
    const targetScreenX = leftPad + availW * 0.5;
    const targetScreenY = topPad + availH * 0.52;

    return zoomIdentity.translate(targetScreenX - centerX * k, targetScreenY - centerY * k).scale(k);
  }, [layout.bounds, scaleBounds.minK]);

  const computeFitTransformRef = useRef(computeFitTransform);
  computeFitTransformRef.current = computeFitTransform;

  useEffect(() => {
    fitKRef.current = Math.max(0.05, computeFitTransform().k);
  }, [computeFitTransform]);

  const applyTransform = useCallback((next: ZoomTransform) => {
    transformRef.current = next;
    const canvas = canvasRef.current;
    const behavior = zoomBehaviorRef.current;
    if (canvas && behavior) {
      select(canvas).call(behavior.transform, next);
    }
    drawFrameRef.current(performance.now());
  }, []);

  const animateTo = useCallback(
    (target: ZoomTransform, durationMs = 460) => {
      if (reducedMotionRef.current || durationMs <= 0) {
        animRef.current = null;
        applyTransform(target);
        return;
      }
      animRef.current = {
        from: transformRef.current,
        to: target,
        startMs: performance.now(),
        durationMs,
      };
    },
    [applyTransform],
  );

  const fitView = useCallback(
    (animate = true) => {
      animateTo(computeFitTransformRef.current(), animate ? 480 : 0);
    },
    [animateTo],
  );

  const zoomBy = useCallback(
    (factor: number) => {
      const { width, height } = sizeRef.current;
      const current = transformRef.current;
      const nextK = clamp(current.k * factor, scaleBounds.minK, scaleBounds.maxK);
      const cx = width * 0.5;
      const cy = height * 0.5;
      const ratio = nextK / current.k;
      const nextX = cx - (cx - current.x) * ratio;
      const nextY = cy - (cy - current.y) * ratio;
      animateTo(zoomIdentity.translate(nextX, nextY).scale(nextK), 260);
    },
    [animateTo, scaleBounds.maxK, scaleBounds.minK],
  );

  const zoomToNode = useCallback(
    (nodeId: string) => {
      const targetNode = layout.byId.get(nodeId);
      if (!targetNode) return;
      const { width, height } = sizeRef.current;
      const cx = width * 0.5;
      const cy = height * 0.52;
      const desiredK = targetNode.depth <= 1 ? 1.15 : 1.75;
      const targetK = clamp(
        Math.max(transformRef.current.k, desiredK),
        0.75,
        Math.min(3.5, scaleBounds.maxK),
      );
      const next = zoomIdentity
        .translate(cx - targetNode.x * targetK, cy - targetNode.y * targetK)
        .scale(targetK);
      animateTo(next, 500);
    },
    [animateTo, layout.byId, scaleBounds.maxK],
  );

  useImperativeHandle(
    ref,
    () => ({
      zoomIn: () => zoomBy(1.36),
      zoomOut: () => zoomBy(1 / 1.36),
      fitView,
      zoomToNode,
    }),
    [fitView, zoomBy, zoomToNode],
  );

  // Trigger live check-in celebration pulse & climbing sap motes whenever pulseSignal updates.
  useEffect(() => {
    if (!pulseSignal || pulseSignal.id === lastPulseIdRef.current) return;
    lastPulseIdRef.current = pulseSignal.id;

    const targets: LayoutNode[] = [];
    for (const tagId of pulseSignal.tagIds) {
      const found = layout.byTagId.get(tagId);
      if (found) targets.push(found);
    }
    if (targets.length === 0 && pulseSignal.category) {
      const catNode = layout.byCategory.get(pulseSignal.category.trim().toLowerCase());
      if (catNode) targets.push(catNode);
    }
    if (targets.length === 0) {
      targets.push(layout.focusNode);
    }

    const edgeSet = new Map<string, LayoutEdge>();
    for (const target of targets) {
      const lineage = [target.id, ...target.ancestorIds];
      for (const id of lineage) {
        const edge = edgeByTargetId.get(id);
        if (edge) edgeSet.set(edge.id, edge);
      }
    }

    pulseRef.current = {
      id: pulseSignal.id,
      startMs: performance.now(),
      durationMs: PULSE_DURATION_MS,
      targets,
      pathEdges: [...edgeSet.values()].sort((a, b) => a.depth - b.depth),
    };
    drawFrameRef.current(performance.now());
  }, [edgeByTargetId, layout, pulseSignal]);

  // Keep canvas resized crisply to its container.
  useEffect(() => {
    const container = containerRef.current;
    if (!container) return;

    const updateSize = () => {
      const rect = container.getBoundingClientRect();
      const width = Math.max(320, Math.floor(rect.width));
      const height = Math.max(320, Math.floor(rect.height));
      sizeRef.current = { width, height };
      setViewportSize({ width, height });

      const canvas = canvasRef.current;
      if (canvas) {
        const dpr = Math.min(window.devicePixelRatio || 1, 2);
        canvas.width = Math.floor(width * dpr);
        canvas.height = Math.floor(height * dpr);
      }
      fitKRef.current = Math.max(0.05, computeFitTransformRef.current().k);
      drawFrameRef.current(performance.now());
    };

    updateSize();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(updateSize);
    observer.observe(container);
    return () => observer.disconnect();
  }, []);

  // Attach d3-zoom ONCE per canvas mount (prevents transform reset/jump bug when layout updates!).
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;

    const behavior = zoom<HTMLCanvasElement, unknown>()
      .scaleExtent([0.04, 16])
      .on("zoom", (event: D3ZoomEvent<HTMLCanvasElement, unknown>) => {
        if (event.sourceEvent) {
          animRef.current = null;
        }
        transformRef.current = event.transform;
        if (reducedMotionRef.current) {
          drawFrameRef.current(performance.now());
        }
      });

    zoomBehaviorRef.current = behavior;
    const sel = select(canvas);
    sel.call(behavior);
    // Double-click is reserved for drilling into branches (or stepping up from focus heart).
    sel.on("dblclick.zoom", null);

    if (!didInitialFitRef.current) {
      didInitialFitRef.current = true;
      const initial = computeFitTransformRef.current();
      fitKRef.current = Math.max(0.05, initial.k);
      transformRef.current = initial;
      sel.call(behavior.transform, initial);
    }

    return () => {
      sel.on(".zoom", null);
    };
  }, []);

  // Keep d3-zoom scaleExtent updated dynamically without tearing down the behavior.
  useEffect(() => {
    zoomBehaviorRef.current?.scaleExtent([scaleBounds.minK, scaleBounds.maxK]);
  }, [scaleBounds.maxK, scaleBounds.minK]);

  // Refit smoothly when switching mode, drilling into/out of a subtree, or toggling docked Dharma.
  useEffect(() => {
    const nextKey = `${layout.mode}:${layout.focusRootId}`;
    if (lastLayoutKeyRef.current !== nextKey || lastDockedRef.current !== dharmaDocked) {
      lastLayoutKeyRef.current = nextKey;
      lastDockedRef.current = dharmaDocked;
      const raf = window.requestAnimationFrame(() => fitView(true));
      return () => window.cancelAnimationFrame(raf);
    }
    return undefined;
  }, [dharmaDocked, fitView, layout.focusRootId, layout.mode]);

  const drawMinimap = useCallback(
    (transform: ZoomTransform, width: number, height: number) => {
      const mini = minimapRef.current;
      if (!mini || !minimapBackdrop) return;
      const mctx = mini.getContext("2d");
      if (!mctx) return;

      mctx.save();
      mctx.setTransform(2, 0, 0, 2, 0, 0);
      mctx.clearRect(0, 0, MINIMAP_W, MINIMAP_H);
      mctx.drawImage(minimapBackdrop, 0, 0, MINIMAP_W, MINIMAP_H);

      const pad = 10;
      const availW = MINIMAP_W - pad * 2;
      const availH = MINIMAP_H - pad * 2;
      const s = Math.min(availW / layout.bounds.width, availH / layout.bounds.height);
      const cx = (layout.bounds.minX + layout.bounds.maxX) * 0.5;
      const cy = (layout.bounds.minY + layout.bounds.maxY) * 0.5;
      const ox = MINIMAP_W * 0.5 - cx * s;
      const oy = MINIMAP_H * 0.5 - cy * s;

      const worldX0 = -transform.x / transform.k;
      const worldY0 = -transform.y / transform.k;
      const worldX1 = (width - transform.x) / transform.k;
      const worldY1 = (height - transform.y) / transform.k;

      const rx = clamp(worldX0 * s + ox, 1, MINIMAP_W - 2);
      const ry = clamp(worldY0 * s + oy, 1, MINIMAP_H - 2);
      const rx2 = clamp(worldX1 * s + ox, 2, MINIMAP_W - 1);
      const ry2 = clamp(worldY1 * s + oy, 2, MINIMAP_H - 1);
      const rw = Math.max(8, rx2 - rx);
      const rh = Math.max(6, ry2 - ry);

      mctx.fillStyle = theme === "dark" ? "rgba(200, 250, 132, 0.1)" : "rgba(63, 109, 19, 0.1)";
      mctx.strokeStyle = theme === "dark" ? "#c8fa84" : "#3f6d13";
      mctx.lineWidth = 1.1;
      mctx.fillRect(rx, ry, rw, rh);
      mctx.strokeRect(rx, ry, rw, rh);
      mctx.restore();
    },
    [layout.bounds, minimapBackdrop, theme],
  );

  // Core 60 FPS Canvas 2D renderer with quadtree frustum culling and 3-tier LOD.
  const drawFrame = useCallback(
    (nowMs: number) => {
      const canvas = canvasRef.current;
      if (!canvas) return;
      const ctx = canvas.getContext("2d");
      if (!ctx) return;

      const anim = animRef.current;
      if (anim) {
        const t = clamp((nowMs - anim.startMs) / anim.durationMs, 0, 1);
        const eased = 1 - (1 - t) ** 3;
        const nextK = anim.from.k + (anim.to.k - anim.from.k) * eased;
        const nextX = anim.from.x + (anim.to.x - anim.from.x) * eased;
        const nextY = anim.from.y + (anim.to.y - anim.from.y) * eased;
        const nextTransform = zoomIdentity.translate(nextX, nextY).scale(nextK);
        transformRef.current = nextTransform;
        if (zoomBehaviorRef.current) {
          select(canvas).call(zoomBehaviorRef.current.transform, nextTransform);
        }
        if (t >= 1) animRef.current = null;
      }

      const { width, height } = sizeRef.current;
      const dpr = canvas.width > 0 ? canvas.width / Math.max(1, width) : 1;
      const isDark = theme === "dark";
      const tSec = nowMs * 0.001;
      const transform = transformRef.current;
      const k = transform.k;
      const isScoped = layout.focusRootId !== "root";
      const scopePalette = isScoped
        ? (paletteCache.get(layout.focusNode.category) ?? domainPalette(layout.focusNode.category))
        : null;

      ctx.save();
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

      // --- Layer 0: Omni Studio Obsidian / Daylight Paper atmospheric backdrop ---
      const bgGrad = ctx.createRadialGradient(
        width * 0.5,
        height * 0.82,
        20,
        width * 0.5,
        height * 0.65,
        Math.max(width, height) * 0.85,
      );
      if (isDark) {
        if (scopePalette) {
          const [sr, sg, sb] = scopePalette.rgb;
          bgGrad.addColorStop(0, `rgba(${sr}, ${sg}, ${sb}, 0.14)`);
        } else {
          bgGrad.addColorStop(0, "rgba(28, 60, 57, 0.42)");
        }
        bgGrad.addColorStop(0.45, "#121413");
        bgGrad.addColorStop(1, "#101110");
      } else {
        bgGrad.addColorStop(0, "rgba(213, 229, 217, 0.7)");
        bgGrad.addColorStop(0.55, "#f5f5f0");
        bgGrad.addColorStop(1, "#eeefe9");
      }
      ctx.fillStyle = bgGrad;
      ctx.fillRect(0, 0, width, height);

      // Ambient drifting firefly/spore motes in screen space.
      if (!reducedMotionRef.current) {
        const auraColors = scopePalette
          ? [scopePalette.base, scopePalette.core, aura.primaryColor]
          : [aura.primaryColor, aura.secondaryColor, aura.tertiaryColor];
        ctx.save();
        for (const mote of AMBIENT_MOTES) {
          const yFrac = (mote.ny - tSec * mote.speed) % 1;
          const sy = (yFrac < 0 ? yFrac + 1 : yFrac) * height;
          const sx = (mote.nx + Math.sin(tSec * 0.45 + mote.phase) * 0.018) * width;
          const twinkle = 0.25 + 0.35 * (0.5 + 0.5 * Math.sin(tSec * 1.4 + mote.phase));
          ctx.globalAlpha = isDark ? twinkle * 0.4 : twinkle * 0.2;
          ctx.fillStyle = auraColors[mote.colorIndex] ?? aura.primaryColor;
          ctx.beginPath();
          ctx.arc(sx, sy, mote.size, 0, Math.PI * 2);
          ctx.fill();
        }
        ctx.restore();
      }

      // Enter world space.
      ctx.save();
      ctx.translate(transform.x, transform.y);
      ctx.scale(k, k);

      const margin = 90 / k;
      const viewMinX = -transform.x / k - margin;
      const viewMaxX = (width - transform.x) / k + margin;
      const viewMinY = -transform.y / k - margin;
      const viewMaxY = (height - transform.y) / k + margin;

      // Subtle sacred conservatory concentric rings behind the tree crown.
      ctx.save();
      ctx.strokeStyle = isDark ? "rgba(214, 232, 224, 0.032)" : "rgba(22, 36, 28, 0.045)";
      ctx.lineWidth = 1 / k;
      const ringCenterY = layout.crownY * 1.25;
      for (const ringR of [180, 340, 560]) {
        ctx.beginPath();
        ctx.arc(0, ringCenterY, ringR, 0, Math.PI * 2);
        ctx.stroke();
      }
      ctx.restore();

      // --- Layer 1: Central Atma Aura (or domain-tinted subtree aura) & grounding roots ---
      const breath = reducedMotionRef.current ? 1 : 0.94 + 0.06 * Math.sin(tSec * 1.1);
      const auraCenterY = layout.crownY * 0.42;
      const auraRadius = Math.max(150, Math.min(340, layout.bounds.height * 0.36)) * breath;
      const primaryHalo = scopePalette ? scopePalette.base : aura.primaryColor;
      const secondaryHalo = scopePalette ? scopePalette.core : aura.secondaryColor;
      const tertiaryHalo = scopePalette ? scopePalette.deep : aura.tertiaryColor;

      ctx.save();
      if (isDark) ctx.globalCompositeOperation = "lighter";
      const outerAura = ctx.createRadialGradient(0, auraCenterY, 8, 0, auraCenterY, auraRadius);
      outerAura.addColorStop(
        0,
        !scopePalette && aura.dormant ? "rgba(100, 120, 110, 0.24)" : `${primaryHalo}36`,
      );
      outerAura.addColorStop(
        0.42,
        !scopePalette && aura.dormant ? "rgba(51, 65, 85, 0.12)" : `${secondaryHalo}20`,
      );
      outerAura.addColorStop(
        0.75,
        !scopePalette && aura.dormant ? "rgba(30, 41, 59, 0.04)" : `${tertiaryHalo}10`,
      );
      outerAura.addColorStop(1, "rgba(0, 0, 0, 0)");
      ctx.fillStyle = outerAura;
      ctx.beginPath();
      ctx.arc(0, auraCenterY, auraRadius, 0, Math.PI * 2);
      ctx.fill();

      const heartAura = ctx.createRadialGradient(0, 0, 2, 0, 0, 74 * breath);
      heartAura.addColorStop(
        0,
        !scopePalette && aura.dormant ? "rgba(148, 163, 184, 0.35)" : `${primaryHalo}58`,
      );
      heartAura.addColorStop(
        0.55,
        !scopePalette && aura.dormant ? "rgba(71, 85, 105, 0.12)" : `${secondaryHalo}20`,
      );
      heartAura.addColorStop(1, "rgba(0, 0, 0, 0)");
      ctx.fillStyle = heartAura;
      ctx.beginPath();
      ctx.arc(0, 0, 74 * breath, 0, Math.PI * 2);
      ctx.fill();
      ctx.restore();

      const barkColor = isDark ? "#1a2b25" : "#4a4036";
      const barkSubtle = isDark ? "rgba(32, 52, 45, 0.72)" : "rgba(74, 64, 54, 0.45)";
      const rootCurves: ReadonlyArray<[number, number, number, number, number, number, number]> = [
        [-4, 4, -22, 18, -56, 28, -92],
        [-2, 5, -14, 24, -34, 34, -52],
        [0, 6, -4, 26, -8, 40, -14],
        [2, 5, 15, 24, 36, 35, 58],
        [4, 4, 24, 18, 60, 28, 96],
      ];
      ctx.save();
      ctx.lineCap = "round";
      ctx.strokeStyle = barkSubtle;
      for (let i = 0; i < rootCurves.length; i += 1) {
        const rc = rootCurves[i];
        if (!rc) continue;
        const [rx1, ry1, rcx1, rcy1, rcx2, rcy2, rx2] = rc;
        ctx.lineWidth = i === 1 || i === 3 ? 4.2 : i === 2 ? 3.2 : 2.6;
        ctx.beginPath();
        ctx.moveTo(rx1, ry1);
        ctx.bezierCurveTo(rcx1, rcy1, rcx2, rcy2, rx2, rcy2 + 12);
        ctx.stroke();
      }
      ctx.restore();

      // Semantic zoom ratios: foliage clouds part smoothly as you zoom in while deep twigs fade in.
      const zoomRatio = k / Math.max(0.05, fitKRef.current);
      const crownOpacity = 1 - smoothstep(1.25, 2.35, zoomRatio);
      const deepTwigAlpha = smoothstep(1.1, 2.0, zoomRatio);

      // Highlighted lineage & hover/focus bloom subtree (node + ancestors + direct/rosette children).
      const focusNode =
        hoveredNodeRef.current ?? (selectedNodeId ? (layout.byId.get(selectedNodeId) ?? null) : null);
      const lineageSet = new Set<string>();
      const focusSubtreeSet = new Set<string>();
      if (focusNode) {
        lineageSet.add(focusNode.id);
        focusSubtreeSet.add(focusNode.id);
        for (const anc of focusNode.ancestorIds) {
          lineageSet.add(anc);
          focusSubtreeSet.add(anc);
        }
        const directChildren = directChildrenByParentId.get(focusNode.id);
        if (directChildren) {
          for (const childId of directChildren) {
            focusSubtreeSet.add(childId);
          }
        }
      }
      const hasBranchFocus = Boolean(focusNode && focusNode.depth > 0);
      const focusCrownSet = new Set<string>();
      if (focusNode && layout.crowns.length > 0) {
        if (focusNode.rosetteCenterId) {
          focusCrownSet.add(focusNode.rosetteCenterId);
        }
        for (const crown of layout.crowns) {
          if (
            focusSubtreeSet.has(crown.nodeId) ||
            crown.nodeId === focusNode.id ||
            crown.nodeId === focusNode.rosetteCenterId
          ) {
            focusCrownSet.add(crown.id);
            focusCrownSet.add(crown.nodeId);
          }
        }
      }

      // --- Layer 1B: Bioluminescent Foliage Clouds & Constellation Clusters ---
      if (crownOpacity > 0.03 && layout.crowns.length > 0) {
        ctx.save();
        for (const crown of layout.crowns) {
          const cullR = crown.radius * 1.45;
          if (
            crown.x + cullR < viewMinX ||
            crown.x - cullR > viewMaxX ||
            crown.y + cullR < viewMinY ||
            crown.y - cullR > viewMaxY
          ) {
            continue;
          }

          const palette = paletteCache.get(crown.category) ?? domainPalette(crown.category);
          const [r, g, b] = palette.rgb;
          const [cr, cg, cb] = palette.coreRgb;
          const isLit = crown.litDescendants > 0 || crown.points > 0;
          const sprite = getFoliageSprite(palette, theme, isLit);
          const isFocusedCrown = focusCrownSet.has(crown.id) || focusCrownSet.has(crown.nodeId);
          const focusMul = hasBranchFocus ? (isFocusedCrown ? 1.15 : 0.35) : 1;
          const crownAlpha = clamp(crownOpacity * focusMul, 0, 1);
          const phase = seededJitter(crown.id, 37) * Math.PI;
          const crownBreath = reducedMotionRef.current
            ? 1
            : crown.hasHotDescendant
              ? 0.96 + 0.06 * Math.sin(tSec * 1.7 + phase)
              : 0.985 + 0.025 * Math.sin(tSec * 0.95 + phase);
          const lobeScale = crown.isRosette ? 1.06 : 0.92;

          if (sprite) {
            ctx.save();
            if (isDark) ctx.globalCompositeOperation = "lighter";

            const mainDiam = crown.radius * 2.45 * lobeScale * crownBreath;
            ctx.globalAlpha = crownAlpha * (isLit ? 0.92 : 0.72);
            ctx.drawImage(sprite, crown.x - mainDiam * 0.5, crown.y - mainDiam * 0.5, mainDiam, mainDiam);

            const angleA = seededJitter(crown.id, 53) * Math.PI;
            const offsetDistA = crown.radius * 0.34;
            const lobeDiamA = crown.radius * 1.82 * lobeScale * crownBreath;
            const lxA = crown.x + Math.cos(angleA) * offsetDistA;
            const lyA = crown.y + Math.sin(angleA) * offsetDistA;
            ctx.globalAlpha = crownAlpha * (isLit ? 0.76 : 0.54);
            ctx.drawImage(sprite, lxA - lobeDiamA * 0.5, lyA - lobeDiamA * 0.5, lobeDiamA, lobeDiamA);

            const angleB = angleA + 2.15 + seededJitter(crown.id, 71) * 0.5;
            const offsetDistB = crown.radius * 0.31;
            const lobeDiamB = crown.radius * 1.65 * lobeScale * crownBreath;
            const lxB = crown.x + Math.cos(angleB) * offsetDistB;
            const lyB = crown.y + Math.sin(angleB) * offsetDistB;
            ctx.globalAlpha = crownAlpha * (isLit ? 0.68 : 0.48);
            ctx.drawImage(sprite, lxB - lobeDiamB * 0.5, lyB - lobeDiamB * 0.5, lobeDiamB, lobeDiamB);

            ctx.restore();
          }

          if (crown.sparks.length > 0) {
            const litSparks: Array<{ spark: CrownSpark; x: number; y: number }> = [];
            for (const spark of crown.sparks) {
              if (spark.lit) {
                litSparks.push({
                  spark,
                  x: crown.x + spark.dx * crownBreath,
                  y: crown.y + spark.dy * crownBreath,
                });
              }
            }

            // Delicate constellation starlight filaments connecting nearby lit sparks.
            if (litSparks.length >= 2) {
              const maxLinkDist = crown.radius * 0.78;
              const maxLinkDistSq = maxLinkDist * maxLinkDist;
              const drawnPairs = new Set<string>();

              ctx.save();
              if (isDark) ctx.globalCompositeOperation = "lighter";
              ctx.strokeStyle = isDark ? `rgba(${cr}, ${cg}, ${cb}, 0.85)` : `rgba(${r}, ${g}, ${b}, 0.72)`;
              ctx.lineWidth = 0.65 / Math.sqrt(Math.max(0.05, k));
              ctx.globalAlpha = crownAlpha * (isDark ? 0.3 : 0.22);
              ctx.beginPath();

              for (let i = 0; i < litSparks.length; i += 1) {
                const a = litSparks[i];
                if (!a) continue;
                let best1Idx = -1;
                let best1Dist = maxLinkDistSq;
                let best2Idx = -1;
                let best2Dist = maxLinkDistSq;

                for (let j = 0; j < litSparks.length; j += 1) {
                  if (i === j) continue;
                  const bSpark = litSparks[j];
                  if (!bSpark) continue;
                  const ddx = bSpark.x - a.x;
                  const ddy = bSpark.y - a.y;
                  const d2 = ddx * ddx + ddy * ddy;
                  if (d2 > maxLinkDistSq || d2 < 0.01) continue;
                  if (d2 < best1Dist) {
                    best2Idx = best1Idx;
                    best2Dist = best1Dist;
                    best1Idx = j;
                    best1Dist = d2;
                  } else if (d2 < best2Dist) {
                    best2Idx = j;
                    best2Dist = d2;
                  }
                }

                for (const neighborIdx of [best1Idx, best2Idx]) {
                  if (neighborIdx < 0) continue;
                  const pairKey = i < neighborIdx ? `${i}:${neighborIdx}` : `${neighborIdx}:${i}`;
                  if (drawnPairs.has(pairKey)) continue;
                  const target = litSparks[neighborIdx];
                  if (!target) continue;
                  drawnPairs.add(pairKey);
                  ctx.moveTo(a.x, a.y);
                  ctx.lineTo(target.x, target.y);
                }
              }

              ctx.stroke();
              ctx.restore();
            }

            // Crisp constellation star-sparks inside the foliage cloud.
            ctx.save();
            const invSqrtK = 1 / Math.sqrt(Math.max(0.05, k));
            for (let i = 0; i < crown.sparks.length; i += 1) {
              const spark = crown.sparks[i];
              if (!spark) continue;
              const sx = crown.x + spark.dx * crownBreath;
              const sy = crown.y + spark.dy * crownBreath;

              if (spark.verified) {
                const twinkle = reducedMotionRef.current
                  ? 1
                  : 0.86 + 0.14 * Math.sin(tSec * 2.1 + i * 1.7 + phase);
                ctx.globalAlpha = crownAlpha * (isDark ? 0.96 : 0.85) * twinkle;
                ctx.save();
                ctx.translate(sx, sy);
                drawVerifiedStar(
                  ctx,
                  Math.max(spark.size * 1.45, 2.5 * invSqrtK),
                  isDark ? "#ffffff" : palette.deep,
                );
                ctx.restore();
              } else if (spark.lit) {
                const twinkle = reducedMotionRef.current
                  ? 1
                  : 0.82 + 0.18 * Math.sin(tSec * 1.6 + i * 2.3 + phase);
                ctx.globalAlpha = crownAlpha * (isDark ? 0.88 : 0.72) * twinkle;
                ctx.fillStyle = isDark ? palette.core : palette.base;
                ctx.beginPath();
                ctx.arc(sx, sy, Math.max(spark.size * 0.78, 1.35 * invSqrtK), 0, Math.PI * 2);
                ctx.fill();
              } else {
                ctx.globalAlpha = crownAlpha * (isDark ? 0.36 : 0.28);
                ctx.fillStyle = `rgba(${r}, ${g}, ${b}, 1)`;
                ctx.beginPath();
                ctx.arc(sx, sy, Math.max(spark.size * 0.55, 1.0 * invSqrtK), 0, Math.PI * 2);
                ctx.fill();
              }
            }
            ctx.restore();
          }
        }
        ctx.globalAlpha = 1;
        ctx.restore();
      }

      // --- Layer 2: Tapered bark & luminous sap veins (using precomputed edge AABBs) ---
      ctx.lineCap = "round";
      ctx.lineJoin = "round";
      const isMacro = k < 0.55;
      const isUltraMacro = k < 0.25;
      const dormantEdgeStroke = isDark ? "rgba(28, 46, 40, 0.52)" : "rgba(96, 86, 74, 0.28)";

      for (const edge of layout.edges) {
        if (edge.maxX < viewMinX || edge.minX > viewMaxX || edge.maxY < viewMinY || edge.minY > viewMaxY) {
          continue;
        }

        const onLineage = lineageSet.has(edge.targetId);
        const onFocus = focusSubtreeSet.has(edge.targetId);
        const offFocusDim = hasBranchFocus && !onFocus ? 0.35 : 1;

        if (edge.isRosetteEdge) {
          if (deepTwigAlpha < 0.06 && !onFocus) continue;
          const palette = paletteCache.get(edge.category) ?? domainPalette(edge.category);
          const [r, g, b] = palette.rgb;
          ctx.save();
          ctx.globalAlpha = (onFocus ? 0.9 : deepTwigAlpha * 0.65) * offFocusDim;
          ctx.beginPath();
          ctx.moveTo(edge.x1, edge.y1);
          ctx.bezierCurveTo(edge.cx1, edge.cy1, edge.cx2, edge.cy2, edge.x2, edge.y2);
          ctx.strokeStyle =
            onFocus || edge.isLit
              ? `rgba(${r}, ${g}, ${b}, ${onFocus ? (isDark ? 0.78 : 0.72) : isDark ? 0.54 : 0.46})`
              : dormantEdgeStroke;
          ctx.lineWidth = Math.max(0.55, edge.width * (onFocus ? 0.9 : 0.72));
          ctx.stroke();
          ctx.restore();
          continue;
        }

        if (isUltraMacro && edge.depth >= 2 && !edge.isLit && !onFocus) continue;
        if (isMacro && edge.depth >= 3 && !edge.isLit && !onFocus) continue;

        const twigZoomAlpha =
          layout.crowns.length > 0 && edge.depth >= 3 && !onFocus ? Math.max(0.08, deepTwigAlpha) : 1;
        const edgeAlpha = twigZoomAlpha * offFocusDim;
        if (edgeAlpha <= 0.02) continue;

        const palette = paletteCache.get(edge.category) ?? domainPalette(edge.category);
        ctx.globalAlpha = edgeAlpha;

        if (edge.depth === 1) {
          drawTaperedBranch(ctx, edge, barkColor, 10);
        } else {
          ctx.beginPath();
          ctx.moveTo(edge.x1, edge.y1);
          if (isUltraMacro && !onFocus) {
            ctx.lineTo(edge.x2, edge.y2);
          } else {
            ctx.bezierCurveTo(edge.cx1, edge.cy1, edge.cx2, edge.cy2, edge.x2, edge.y2);
          }
          ctx.strokeStyle = edge.isLit ? barkColor : dormantEdgeStroke;
          ctx.lineWidth = edge.width;
          ctx.stroke();
        }

        if (edge.isLit || onLineage || (onFocus && focusNode !== null && edge.sourceId === focusNode.id)) {
          const [r, g, b] = palette.rgb;
          ctx.beginPath();
          ctx.moveTo(edge.x1, edge.y1);
          if (isUltraMacro && !onFocus) {
            ctx.lineTo(edge.x2, edge.y2);
          } else {
            ctx.bezierCurveTo(edge.cx1, edge.cy1, edge.cx2, edge.cy2, edge.x2, edge.y2);
          }
          const sapAlpha = onLineage
            ? isDark
              ? 0.92
              : 0.85
            : onFocus
              ? isDark
                ? 0.78
                : 0.72
              : edge.depth === 1
                ? isDark
                  ? 0.52
                  : 0.45
                : isDark
                  ? 0.44
                  : 0.36;
          ctx.strokeStyle = `rgba(${r}, ${g}, ${b}, ${sapAlpha})`;
          ctx.lineWidth = Math.max(0.95, edge.width * (onLineage ? 0.52 : onFocus ? 0.46 : 0.34));
          ctx.stroke();
        }
      }
      ctx.globalAlpha = 1;

      // Query ONLY nodes intersecting the current world viewport via O(log N + K) quadtree!
      const visibleNodes = visibleNodesScratchRef.current;
      queryViewportNodes(hitIndex, viewMinX, viewMinY, viewMaxX, viewMaxY, visibleNodes);

      // --- Layer 3A: Pre-rendered radial glow sprites ---
      ctx.save();
      if (isDark) ctx.globalCompositeOperation = "lighter";
      for (const node of visibleNodes) {
        if (node.depth === 0) continue;
        const isFocused = node.id === selectedNodeId || node.id === hoveredNodeRef.current?.id;
        if (!node.isLit && node.activeTasks === 0 && !node.isCluster && !isFocused) {
          continue;
        }

        const palette = paletteCache.get(node.category) ?? domainPalette(node.category);
        const sprite = getGlowSprite(palette, theme, node.hasVerified);
        if (!sprite) continue;

        let alpha = 0.24;
        if (node.isLit) {
          if (node.recency === "hot") {
            const phase = seededJitter(node.id, 19) * Math.PI;
            alpha = reducedMotionRef.current
              ? 0.94
              : 0.86 + 0.14 * (0.5 + 0.5 * Math.sin(tSec * 2.2 + phase));
          } else if (node.recency === "warm") {
            alpha = 0.82;
          } else {
            alpha = 0.62;
          }
        } else if (node.activeTasks > 0) {
          alpha = 0.34;
        } else if (node.isCluster) {
          alpha = 0.28;
        }
        if (isFocused) alpha = Math.min(1, alpha + 0.25);

        const inFocus = focusSubtreeSet.has(node.id);
        const isRosetteMacroSpark =
          node.isRosetteLeaf && zoomRatio < 1.15 && !inFocus && node.recency !== "hot";
        if (hasBranchFocus && !inFocus) alpha *= 0.35;
        if (isRosetteMacroSpark) alpha *= 0.48;

        const glowDiameter =
          node.radius * (isRosetteMacroSpark ? 3.2 : node.hasVerified ? 6.4 : 5.2) * (isFocused ? 1.18 : 1);
        ctx.globalAlpha = alpha;
        ctx.drawImage(
          sprite,
          node.x - glowDiameter * 0.5,
          node.y - glowDiameter * 0.5,
          glowDiameter,
          glowDiameter,
        );
      }
      ctx.restore();

      // --- Layer 3B: 3-Tier LOD Botanical Leaves, Cluster Buds, Dokim Stars & Focus Heart ---
      for (const node of visibleNodes) {
        const isSelected = node.id === selectedNodeId;
        const isHovered = node.id === hoveredNodeRef.current?.id;
        const isFocused = isSelected || isHovered;

        if (node.depth === 0) {
          ctx.globalAlpha = 1;
          const heartR = node.radius * (isFocused ? 1.14 : 1);
          const heartGrad = ctx.createRadialGradient(-3, -4, 1, 0, 0, heartR);
          if (scopePalette) {
            heartGrad.addColorStop(0, "#ffffff");
            heartGrad.addColorStop(0.36, scopePalette.core);
            heartGrad.addColorStop(0.75, scopePalette.base);
            heartGrad.addColorStop(1, scopePalette.deep);
          } else if (aura.dormant) {
            heartGrad.addColorStop(0, "#e2e8f0");
            heartGrad.addColorStop(0.55, "#64786e");
            heartGrad.addColorStop(1, "#1e293b");
          } else {
            heartGrad.addColorStop(0, "#ffffff");
            heartGrad.addColorStop(0.38, aura.primaryColor);
            heartGrad.addColorStop(0.78, aura.secondaryColor);
            heartGrad.addColorStop(1, aura.tertiaryColor);
          }
          ctx.beginPath();
          ctx.arc(0, 0, heartR, 0, Math.PI * 2);
          ctx.fillStyle = heartGrad;
          ctx.fill();

          ctx.beginPath();
          ctx.arc(0, 0, heartR + 3.4, 0, Math.PI * 2);
          ctx.strokeStyle = scopePalette
            ? `${scopePalette.core}88`
            : isDark
              ? "rgba(237, 243, 238, 0.35)"
              : "rgba(22, 32, 28, 0.25)";
          ctx.lineWidth = isScoped ? 1.4 : 1.1;
          ctx.stroke();
          continue;
        }

        const palette = paletteCache.get(node.category) ?? domainPalette(node.category);
        const [r, g, b] = palette.rgb;
        const [cr, cg, cb] = palette.coreRgb;
        const inFocus = focusSubtreeSet.has(node.id);
        ctx.globalAlpha = hasBranchFocus && !inFocus ? 0.35 : 1;
        const radius = node.radius * (isFocused ? 1.18 : 1);
        const screenRadius = radius * k;

        // Rosette leaves appear as compact luminous star/berry sparks at macro zoom inside their foliage cloud.
        if (node.isRosetteLeaf && zoomRatio < 1.15 && !inFocus && node.recency !== "hot") {
          const sparkR = Math.max(radius * 0.72, 1.3 / k);
          if (node.hasVerified) {
            ctx.save();
            ctx.translate(node.x, node.y);
            drawVerifiedStar(ctx, Math.max(sparkR * 1.35, 2.2 / k), isDark ? "#ffffff" : palette.deep);
            ctx.restore();
          } else {
            ctx.beginPath();
            ctx.arc(node.x, node.y, sparkR, 0, Math.PI * 2);
            ctx.fillStyle = node.isLit
              ? isDark
                ? palette.core
                : palette.base
              : node.activeTasks > 0
                ? `rgba(${r}, ${g}, ${b}, 0.58)`
                : `rgba(${r}, ${g}, ${b}, 0.32)`;
            ctx.fill();
          }
          continue;
        }

        // LOD 1 (Macro / Sub-pixel): fast crisp circle without transform or gradient allocation.
        if (screenRadius < 2.2 && !isFocused && !node.isCluster) {
          ctx.beginPath();
          ctx.arc(node.x, node.y, Math.max(radius, 1.4 / k), 0, Math.PI * 2);
          ctx.fillStyle = node.isLit
            ? palette.base
            : node.activeTasks > 0
              ? `rgba(${r}, ${g}, ${b}, 0.55)`
              : `rgba(${r}, ${g}, ${b}, 0.3)`;
          ctx.fill();
          continue;
        }

        // Cluster Bloom Ring: signals a folded subtree ready to drill into!
        if (node.isCluster) {
          ctx.save();
          ctx.beginPath();
          ctx.setLineDash([3 / Math.sqrt(k), 2.5 / Math.sqrt(k)]);
          ctx.arc(node.x, node.y, radius * 1.55, 0, Math.PI * 2);
          ctx.strokeStyle = isFocused
            ? isDark
              ? `rgba(${cr}, ${cg}, ${cb}, 0.92)`
              : `rgba(${r}, ${g}, ${b}, 0.95)`
            : isDark
              ? `rgba(${r}, ${g}, ${b}, 0.56)`
              : `rgba(${r}, ${g}, ${b}, 0.65)`;
          ctx.lineWidth = (isFocused ? 1.5 : 1.05) / Math.sqrt(k);
          ctx.stroke();
          ctx.restore();
        } else if (node.hasVerified || isFocused) {
          ctx.beginPath();
          ctx.arc(node.x, node.y, radius * (isSelected ? 1.65 : 1.42), 0, Math.PI * 2);
          ctx.strokeStyle = isFocused
            ? isDark
              ? `rgba(${cr}, ${cg}, ${cb}, 0.88)`
              : `rgba(${r}, ${g}, ${b}, 0.92)`
            : isDark
              ? `rgba(${cr}, ${cg}, ${cb}, 0.42)`
              : `rgba(${r}, ${g}, ${b}, 0.55)`;
          ctx.lineWidth = (isSelected ? 1.6 : 1.05) / Math.sqrt(k);
          ctx.stroke();
        }

        ctx.save();
        ctx.translate(node.x, node.y);
        ctx.rotate(node.angle);

        const length = radius * 2.35;
        const halfWidth = radius * 0.82;
        traceLeafPath(ctx, length, halfWidth);

        const useFullDetail = screenRadius >= 5.2 || isFocused;

        if (node.isLit) {
          if (useFullDetail) {
            const leafGrad = ctx.createLinearGradient(-length * 0.35, 0, length * 0.65, 0);
            leafGrad.addColorStop(0, palette.deep);
            leafGrad.addColorStop(isDark ? 0.45 : 0.55, palette.base);
            leafGrad.addColorStop(1, isDark ? palette.core : palette.base);
            ctx.fillStyle = leafGrad;
          } else {
            // LOD 2 (Meso): solid cached domain tone skips per-leaf gradient allocation.
            ctx.fillStyle = palette.base;
          }
          ctx.fill();

          if (useFullDetail && radius >= 6.5) {
            ctx.beginPath();
            ctx.moveTo(-length * 0.25, 0);
            ctx.lineTo(length * 0.42, 0);
            ctx.strokeStyle = isDark ? `rgba(${cr}, ${cg}, ${cb}, 0.48)` : "rgba(255, 255, 255, 0.55)";
            ctx.lineWidth = 0.85;
            ctx.stroke();
          }

          if (node.hasVerified && (useFullDetail || screenRadius >= 3.6)) {
            drawVerifiedStar(ctx, Math.max(2.6, radius * 0.48), isDark ? "#ffffff" : "#fefce8");
          }
        } else if (node.activeTasks > 0 || node.isCluster) {
          ctx.fillStyle = isDark
            ? `rgba(${r}, ${g}, ${b}, ${node.isCluster ? 0.36 : 0.28})`
            : `rgba(${r}, ${g}, ${b}, ${node.isCluster ? 0.32 : 0.24})`;
          ctx.fill();
          ctx.strokeStyle = isDark ? `rgba(${cr}, ${cg}, ${cb}, 0.72)` : `rgba(${r}, ${g}, ${b}, 0.85)`;
          ctx.lineWidth = 1.1;
          ctx.stroke();
        } else {
          ctx.fillStyle = isDark ? `rgba(${r}, ${g}, ${b}, 0.26)` : `rgba(${r}, ${g}, ${b}, 0.34)`;
          ctx.fill();
          if (useFullDetail) {
            ctx.strokeStyle = isDark ? "rgba(214, 232, 224, 0.16)" : "rgba(22, 36, 28, 0.18)";
            ctx.lineWidth = 0.7;
            ctx.stroke();
          }
        }

        ctx.restore();
      }
      ctx.globalAlpha = 1;

      // --- Layer 4: Live Check-In Celebration Ripple + Climbing Sap Motes ---
      const activePulse = pulseRef.current;
      if (activePulse) {
        const elapsed = nowMs - activePulse.startMs;
        if (elapsed >= activePulse.durationMs) {
          pulseRef.current = null;
        } else {
          const progress = clamp(elapsed / activePulse.durationMs, 0, 1);
          ctx.save();
          if (isDark) ctx.globalCompositeOperation = "lighter";

          if (activePulse.pathEdges.length > 0 && progress < 0.72) {
            const pathCount = activePulse.pathEdges.length;
            for (let moteIdx = 0; moteIdx < 3; moteIdx += 1) {
              const localP = clamp((progress - moteIdx * 0.08) / 0.56, 0, 1);
              if (localP <= 0 || localP >= 1) continue;
              const scaled = localP * pathCount;
              const edgeIdx = Math.min(pathCount - 1, Math.floor(scaled));
              const edgeT = scaled - edgeIdx;
              const edge = activePulse.pathEdges[edgeIdx];
              if (!edge) continue;
              const pos = cubicPoint(edge, edgeT);
              const pal = paletteCache.get(edge.category) ?? domainPalette(edge.category);
              ctx.beginPath();
              ctx.arc(pos.x, pos.y, 4.2 - moteIdx * 0.7, 0, Math.PI * 2);
              ctx.fillStyle = pal.core;
              ctx.globalAlpha = (1 - localP * 0.35) * 0.92;
              ctx.fill();
            }
          }

          for (const target of activePulse.targets) {
            const pal = paletteCache.get(target.category) ?? domainPalette(target.category);
            const [r, g, b] = pal.rgb;
            for (const offset of [0, 0.16]) {
              const rp = clamp((progress - offset) / (1 - offset), 0, 1);
              if (rp <= 0) continue;
              const eased = 1 - (1 - rp) ** 2;
              const ringR = target.radius + eased * 68;
              ctx.beginPath();
              ctx.arc(target.x, target.y, ringR, 0, Math.PI * 2);
              ctx.strokeStyle = `rgba(${r}, ${g}, ${b}, ${(1 - rp) * 0.85})`;
              ctx.lineWidth = (2.8 - rp * 1.8) / Math.sqrt(k);
              ctx.stroke();
            }
          }
          ctx.restore();
        }
      }

      ctx.restore(); // Exit world space -> screen space for razor-sharp labels!

      // --- Layer 5: 3-Tier Semantic Zoom Labels with Cached Metrics & Collision Culling ---
      const placed: LabelRect[] = [];
      const candidates: LayoutNode[] = [];
      const seenCandidates = new Set<string>();

      const pushCandidate = (node: LayoutNode | null | undefined) => {
        if (!node || node.depth === 0 || seenCandidates.has(node.id)) return;
        const sx = node.x * k + transform.x;
        const sy = node.y * k + transform.y;
        if (sx < -40 || sx > width + 40 || sy < -30 || sy > height + 30) return;
        seenCandidates.add(node.id);
        candidates.push(node);
      };

      // Priority 1: Hovered & selected nodes always claim label space first.
      pushCandidate(hoveredNodeRef.current);
      if (selectedNodeId) pushCandidate(layout.byId.get(selectedNodeId));

      // Priority 2: Direct children of the focus root at every zoom tier.
      for (const node of labelOrder) {
        if (node.depth === 1) pushCandidate(node);
      }

      // Priority 3 (Mid & Micro): Focused lineage + top lit/cluster L2 branches.
      if (k >= 0.48) {
        if (focusNode) {
          for (const ancId of focusNode.ancestorIds) {
            pushCandidate(layout.byId.get(ancId));
          }
        }
        let l2Added = 0;
        for (const node of labelOrder) {
          if (
            node.depth === 2 &&
            (node.isLit || node.activeTasks > 0 || node.isCluster || layout.litNodeCount === 0)
          ) {
            pushCandidate(node);
            l2Added += 1;
            if (k < 1.25 && l2Added >= 22) break;
          }
        }
      }

      // Priority 4 (Micro): Visible leaves & deeper branches (capped at 120 candidates so collision stays O(1)).
      if (k >= 1.25) {
        for (const node of labelOrder) {
          pushCandidate(node);
          if (candidates.length >= 120) break;
        }
      }

      ctx.save();
      ctx.textBaseline = "middle";
      ctx.textAlign = "center";

      const displayFontFamily = '"Space Grotesk Variable", -apple-system, BlinkMacSystemFont, sans-serif';
      const monoFontFamily = '"IBM Plex Mono", ui-monospace, monospace';

      for (const node of candidates) {
        const sx = node.x * k + transform.x;
        const sy = node.y * k + transform.y;
        const isL1 = node.depth === 1;
        const isFocused = node.id === selectedNodeId || node.id === hoveredNodeRef.current?.id;
        const showPoints = (k >= 1.25 || isL1 || isFocused) && node.points > 0;
        const showClusterBadge = node.isCluster && (k >= 0.45 || isL1 || isFocused);

        const labelText = node.name.length > 26 ? `${node.name.slice(0, 25)}…` : node.name;
        const metaText = showClusterBadge
          ? ` +${formatCompactCount(node.hiddenChildren)}`
          : showPoints
            ? ` ${Math.round(node.points)}`
            : "";

        const fontSize = isL1 ? 13 : isFocused ? 12 : 11;
        const nameFont = `${isL1 || isFocused ? 600 : 500} ${fontSize}px ${displayFontFamily}`;
        const metaFont = `600 ${fontSize - 1}px ${monoFontFamily}`;

        const nameW = measureTextCached(ctx, nameFont, labelText);
        const metaW = metaText ? measureTextCached(ctx, metaFont, metaText) : 0;
        const padX = isL1 ? 9 : 7;
        const boxH = fontSize + 8;
        const boxW = nameW + metaW + padX * 2;
        const offsetY = Math.max(14, node.radius * k + 12);
        const boxX = sx - boxW * 0.5;
        const boxY = sy - offsetY - boxH * 0.5;

        const rect: LabelRect = { x: boxX - 3, y: boxY - 2, w: boxW + 6, h: boxH + 4 };
        if (!isFocused && placed.some((r) => rectsOverlap(r, rect))) {
          continue;
        }
        placed.push(rect);

        const pal = paletteCache.get(node.category) ?? domainPalette(node.category);

        ctx.fillStyle = isDark
          ? isFocused
            ? "rgba(25, 27, 26, 0.94)"
            : "rgba(16, 17, 16, 0.82)"
          : isFocused
            ? "rgba(255, 255, 255, 0.96)"
            : "rgba(250, 250, 246, 0.9)";
        ctx.strokeStyle = isFocused
          ? pal.base
          : node.isCluster
            ? `${pal.base}80`
            : isL1
              ? isDark
                ? `${pal.base}52`
                : `${pal.base}66`
              : isDark
                ? "#292c2b"
                : "#dadcd7";
        ctx.lineWidth = isFocused ? 1.25 : 0.9;

        ctx.beginPath();
        ctx.roundRect(boxX, boxY, boxW, boxH, 6);
        ctx.fill();
        ctx.stroke();

        const textCenterY = boxY + boxH * 0.5;
        if (metaText) {
          const startX = sx - (nameW + metaW) * 0.5;
          ctx.textAlign = "left";
          ctx.font = nameFont;
          ctx.fillStyle = isDark ? (node.isLit || isL1 || node.isCluster ? "#f1f2eb" : "#979c99") : "#141614";
          ctx.fillText(labelText, startX, textCenterY);
          ctx.font = metaFont;
          ctx.fillStyle = showClusterBadge ? (isDark ? "#c8fa84" : "#3f6d13") : isDark ? pal.core : pal.deep;
          ctx.fillText(metaText, startX + nameW, textCenterY);
          ctx.textAlign = "center";
        } else {
          ctx.font = nameFont;
          ctx.fillStyle = isDark ? (node.isLit || isL1 ? "#f1f2eb" : "#979c99") : "#141614";
          ctx.fillText(labelText, sx, textCenterY);
        }
      }

      // Draw focus root label below the heart orb when drilled into a subtree.
      if (isScoped) {
        const rx = transform.x;
        const ry = transform.y;
        const rootText = layout.focusNode.name;
        const rootFont = `600 12px ${displayFontFamily}`;
        const rw = measureTextCached(ctx, rootFont, rootText) + 18;
        const rh = 22;
        const bx = rx - rw * 0.5;
        const by = ry + Math.max(20, layout.focusNode.radius * k + 10);
        if (bx + rw > 0 && bx < width && by + rh > 0 && by < height) {
          ctx.fillStyle = isDark ? "rgba(21, 23, 22, 0.92)" : "rgba(255, 255, 255, 0.94)";
          ctx.strokeStyle = scopePalette ? `${scopePalette.base}88` : isDark ? "#292c2b" : "#dadcd7";
          ctx.lineWidth = 1;
          ctx.beginPath();
          ctx.roundRect(bx, by, rw, rh, 6);
          ctx.fill();
          ctx.stroke();
          ctx.font = rootFont;
          ctx.fillStyle = isDark ? "#f1f2eb" : "#141614";
          ctx.fillText(rootText, rx, by + rh * 0.5);
        }
      }

      ctx.restore();
      ctx.restore();

      drawMinimap(transform, width, height);
    },
    [
      aura,
      directChildrenByParentId,
      drawMinimap,
      hitIndex,
      labelOrder,
      layout,
      paletteCache,
      selectedNodeId,
      theme,
    ],
  );

  drawFrameRef.current = drawFrame;

  // Smooth animation loop when visible & motion enabled; on-demand otherwise.
  useEffect(() => {
    let rafId = 0;
    let active = true;

    const tick = (nowMs: number) => {
      if (!active) return;
      if (typeof document === "undefined" || document.visibilityState !== "hidden") {
        drawFrameRef.current(nowMs);
      }
      if (!reducedMotionRef.current || animRef.current !== null || pulseRef.current !== null) {
        rafId = window.requestAnimationFrame(tick);
      }
    };

    drawFrame(performance.now());
    if (!reducedMotionRef.current) {
      rafId = window.requestAnimationFrame(tick);
    }

    return () => {
      active = false;
      if (rafId) window.cancelAnimationFrame(rafId);
    };
  }, [drawFrame]);

  // Pointer hit-testing via O(log N) quadtree.
  const findNodeAtPointer = useCallback(
    (clientX: number, clientY: number): { node: LayoutNode | null; sx: number; sy: number } => {
      const canvas = canvasRef.current;
      if (!canvas) return { node: null, sx: 0, sy: 0 };
      const rect = canvas.getBoundingClientRect();
      const sx = clientX - rect.left;
      const sy = clientY - rect.top;
      const t = transformRef.current;
      const [wx, wy] = t.invert([sx, sy]);
      const searchRadius = Math.max(24 / t.k, 16);
      const hit = hitIndex.find(wx, wy, searchRadius) ?? null;
      return { node: hit, sx, sy };
    },
    [hitIndex],
  );

  const handlePointerMove = useCallback(
    (event: React.PointerEvent<HTMLCanvasElement>) => {
      if (event.buttons === 1 && pointerDownRef.current) {
        const moved = Math.hypot(
          event.clientX - pointerDownRef.current.x,
          event.clientY - pointerDownRef.current.y,
        );
        if (moved > 5) {
          if (hoveredNodeRef.current) {
            hoveredNodeRef.current = null;
            setHoverState(null);
          }
          return;
        }
      }

      const { node, sx, sy } = findNodeAtPointer(event.clientX, event.clientY);
      const prev = hoveredNodeRef.current;
      hoveredNodeRef.current = node;
      if (node) {
        setHoverState({ node, screenX: sx, screenY: sy });
      } else if (prev) {
        setHoverState(null);
      }
      if (reducedMotionRef.current && prev?.id !== node?.id) {
        drawFrameRef.current(performance.now());
      }
    },
    [findNodeAtPointer],
  );

  const handlePointerLeave = useCallback(() => {
    if (hoveredNodeRef.current) {
      hoveredNodeRef.current = null;
      setHoverState(null);
      if (reducedMotionRef.current) drawFrameRef.current(performance.now());
    }
  }, []);

  const handlePointerDown = useCallback((event: React.PointerEvent<HTMLCanvasElement>) => {
    pointerDownRef.current = { x: event.clientX, y: event.clientY };
  }, []);

  const handlePointerUp = useCallback(
    (event: React.PointerEvent<HTMLCanvasElement>) => {
      const down = pointerDownRef.current;
      pointerDownRef.current = null;
      if (!down) return;
      const dist = Math.hypot(event.clientX - down.x, event.clientY - down.y);
      if (dist > 6) return;

      const { node } = findNodeAtPointer(event.clientX, event.clientY);
      onSelectNode(node);
    },
    [findNodeAtPointer, onSelectNode],
  );

  const handleDoubleClick = useCallback(
    (event: React.MouseEvent<HTMLCanvasElement>) => {
      const { node } = findNodeAtPointer(event.clientX, event.clientY);
      if (!node) {
        zoomBy(1.45);
        return;
      }
      if (node.depth === 0) {
        if (layout.focusRootId !== "root") {
          onStepUp?.();
        }
        return;
      }
      if (node.directChildCount > 0 || node.hiddenChildren > 0) {
        onDrillDown?.(node.id);
      } else {
        zoomToNode(node.id);
      }
    },
    [findNodeAtPointer, layout.focusRootId, onDrillDown, onStepUp, zoomBy, zoomToNode],
  );

  const handleMinimapClick = useCallback(
    (event: React.MouseEvent<HTMLCanvasElement>) => {
      const mini = minimapRef.current;
      if (!mini) return;
      const rect = mini.getBoundingClientRect();
      const mx = event.clientX - rect.left;
      const my = event.clientY - rect.top;
      const pad = 10;
      const availW = MINIMAP_W - pad * 2;
      const availH = MINIMAP_H - pad * 2;
      const s = Math.min(availW / layout.bounds.width, availH / layout.bounds.height);
      const cx = (layout.bounds.minX + layout.bounds.maxX) * 0.5;
      const cy = (layout.bounds.minY + layout.bounds.maxY) * 0.5;
      const ox = MINIMAP_W * 0.5 - cx * s;
      const oy = MINIMAP_H * 0.5 - cy * s;

      const worldX = (mx - ox) / s;
      const worldY = (my - oy) / s;
      const { width, height } = sizeRef.current;
      const k = transformRef.current.k;
      animateTo(zoomIdentity.translate(width * 0.5 - worldX * k, height * 0.5 - worldY * k).scale(k), 280);
    },
    [animateTo, layout.bounds],
  );

  const tooltipStyle = useMemo(() => {
    if (!hoverState) return undefined;
    const tipW = 264;
    const tipH = 132;
    const left = clamp(hoverState.screenX + 16, 12, Math.max(12, viewportSize.width - tipW - 12));
    const top = clamp(hoverState.screenY - tipH - 12, 12, Math.max(12, viewportSize.height - tipH - 12));
    return { left, top };
  }, [hoverState, viewportSize.height, viewportSize.width]);

  const hoverPalette = hoverState ? domainPalette(hoverState.node.category) : null;
  const showMinimap =
    Boolean(minimapBackdrop) && viewportSize.width >= 768 && (!inspectorOpen || dharmaDocked);

  return (
    <div ref={containerRef} className="relative h-full w-full overflow-hidden select-none">
      <canvas
        ref={canvasRef}
        aria-label="Interactive Soul Tree canvas"
        className="block h-full w-full touch-none"
        style={{ cursor: hoverState ? "pointer" : "grab" }}
        onPointerMove={handlePointerMove}
        onPointerLeave={handlePointerLeave}
        onPointerDown={handlePointerDown}
        onPointerUp={handlePointerUp}
        onDoubleClick={handleDoubleClick}
      />

      {/* Interactive Overview Minimap for large canopies */}
      {showMinimap && (
        <div
          className="pointer-events-auto absolute right-4 bottom-4 z-20 hidden overflow-hidden rounded-xl border p-1 shadow-xl md:block"
          style={{
            background: "var(--surface-glass)",
            borderColor: "var(--border-subtle)",
            backdropFilter: "blur(16px)",
          }}
        >
          <div className="mb-0.5 flex items-center justify-between px-1">
            <span className="studio-cap" style={{ fontSize: "9px" }}>
              Overview
            </span>
            <span className="font-mono text-[9px] tabular-nums" style={{ color: "var(--ink-muted)" }}>
              {formatCompactCount(layout.nodes.length)}
            </span>
          </div>
          <canvas
            ref={minimapRef}
            width={MINIMAP_W * 2}
            height={MINIMAP_H * 2}
            aria-label="Soul Tree overview minimap"
            onClick={handleMinimapClick}
            className="block cursor-crosshair rounded-lg"
            style={{ width: MINIMAP_W, height: MINIMAP_H }}
          />
        </div>
      )}

      {hoverState && hoverPalette && tooltipStyle && (
        <div
          role="tooltip"
          className="pointer-events-none absolute z-20 w-64 rounded-xl border px-3.5 py-2.5 shadow-2xl transition-opacity duration-150"
          style={{
            ...tooltipStyle,
            background: "var(--surface-glass-strong)",
            borderColor: "var(--border-hover)",
            backdropFilter: "blur(16px)",
            color: "var(--ink-primary)",
          }}
        >
          <div className="flex items-center justify-between gap-2">
            <span className="inline-flex min-w-0 items-center gap-1.5 text-[11px] font-medium tracking-wide uppercase opacity-80">
              <span
                className="h-2 w-2 shrink-0 rounded-full"
                style={{ backgroundColor: hoverPalette.base }}
              />
              <span className="truncate">
                {hoverState.node.kind === "root" ? "Atma Heart" : hoverPalette.label}
              </span>
            </span>
            <span
              className="shrink-0 font-mono text-xs font-semibold tabular-nums"
              style={{ color: theme === "dark" ? hoverPalette.core : hoverPalette.deep }}
            >
              {Math.round(hoverState.node.points)} pts
            </span>
          </div>

          <div
            className="mt-0.5 truncate text-sm font-semibold"
            style={{ fontFamily: 'var(--font-display, "Space Grotesk Variable", sans-serif)' }}
          >
            {hoverState.node.name}
          </div>

          {hoverState.node.pathSegments.length > 1 && (
            <div className="mt-0.5 truncate text-[10px]" style={{ color: "var(--ink-muted)" }}>
              {hoverState.node.pathSegments.slice(0, -1).join(" › ")}
            </div>
          )}

          <div
            className="mt-1.5 flex flex-wrap items-center gap-x-2.5 gap-y-0.5 text-[11px]"
            style={{ color: "var(--ink-secondary)" }}
          >
            {hoverState.node.verifiedPoints > 0 && (
              <span style={{ color: theme === "dark" ? "#a7f3d0" : "#065f46" }}>
                ★ {Math.round(hoverState.node.verifiedPoints)} verified
              </span>
            )}
            {hoverState.node.totalDescendantCount > 0 && (
              <span className="font-mono tabular-nums" style={{ color: "var(--lime)" }}>
                {formatCompactCount(hoverState.node.totalDescendantCount)} sub-nodes
              </span>
            )}
            {hoverState.node.activeTasks > 0 && (
              <span>
                {hoverState.node.activeTasks} active {hoverState.node.activeTasks === 1 ? "task" : "tasks"}
              </span>
            )}
            <span>{formatRecency(hoverState.node.lastCompletedAt, "medium")}</span>
          </div>

          {(hoverState.node.directChildCount > 0 || hoverState.node.hiddenChildren > 0) &&
            hoverState.node.depth > 0 && (
              <div
                className="mt-1.5 border-t pt-1 font-mono text-[10px]"
                style={{ borderColor: "var(--border-subtle)", color: "var(--ink-muted)" }}
              >
                Double-click to drill into branch
              </div>
            )}
          {hoverState.node.depth === 0 && layout.focusRootId !== "root" && (
            <div
              className="mt-1.5 border-t pt-1 font-mono text-[10px]"
              style={{ borderColor: "var(--border-subtle)", color: "var(--ink-muted)" }}
            >
              Double-click to step up to parent
            </div>
          )}
        </div>
      )}
    </div>
  );
});
