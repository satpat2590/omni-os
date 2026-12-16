import { quadtree } from "d3-quadtree";
import { select } from "d3-selection";
import { type D3ZoomEvent, type ZoomBehavior, type ZoomTransform, zoom, zoomIdentity } from "d3-zoom";
import { forwardRef, useCallback, useEffect, useImperativeHandle, useMemo, useRef, useState } from "react";
import type { SoulTreePulse } from "../../screens/SoulTree";
import { type AtmaAura, type DomainPalette, domainPalette } from "../../theme/domains";
import { type LayoutEdge, type LayoutNode, seededJitter, type TreeLayout } from "./treeLayout";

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
  pulseSignal?: SoulTreePulse | null;
  dharmaDocked?: boolean;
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
const PULSE_DURATION_MS = 2200;
const spriteCache = new Map<string, HTMLCanvasElement>();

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

/**
 * Draw a naturally tapered bark limb along a cubic Bézier by computing offset normal profiles.
 * Used for trunk & primary L1 boughs so the spirit tree flares organically at its heart.
 */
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

/** Draw a pointed organic botanical leaf silhouette rotated along the branch's growth tangent. */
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

/** Draw a crisp 4-point star filament inside Dokim-verified leaves. */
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

function formatPracticeAgo(iso: string | null): string {
  if (!iso) return "Dormant";
  const ts = Date.parse(iso);
  if (Number.isNaN(ts)) return "Dormant";
  const diffDays = Math.floor((Date.now() - ts) / 86_400_000);
  if (diffDays <= 0) return "Practiced today";
  if (diffDays === 1) return "Practiced yesterday";
  if (diffDays < 30) return `Practiced ${diffDays}d ago`;
  const months = Math.floor(diffDays / 30);
  return `Practiced ${months}mo ago`;
}

function clamp(v: number, min: number, max: number): number {
  return Math.max(min, Math.min(max, v));
}

function prefersReducedMotion(): boolean {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") return true;
  return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

export const TreeCanvas = forwardRef<TreeCanvasHandle, TreeCanvasProps>(function TreeCanvas(
  { layout, aura, theme, selectedNodeId, onSelectNode, pulseSignal, dharmaDocked = false },
  ref,
) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const zoomBehaviorRef = useRef<ZoomBehavior<HTMLCanvasElement, unknown> | null>(null);
  const transformRef = useRef<ZoomTransform>(zoomIdentity);
  const animRef = useRef<CameraAnim | null>(null);
  const pulseRef = useRef<ActivePulse | null>(null);
  const lastPulseIdRef = useRef<number | null>(null);
  const sizeRef = useRef<{ width: number; height: number }>({ width: 960, height: 680 });
  const hoveredNodeRef = useRef<LayoutNode | null>(null);
  const pointerDownRef = useRef<{ x: number; y: number } | null>(null);
  const didInitialFitRef = useRef(false);
  const lastModeRef = useRef(layout.mode);
  const reducedMotionRef = useRef(prefersReducedMotion());
  const drawFrameRef = useRef<(nowMs: number) => void>(() => {});

  const [hoverState, setHoverState] = useState<HoverState | null>(null);
  const [viewportSize, setViewportSize] = useState<{ width: number; height: number }>({
    width: 960,
    height: 680,
  });

  // O(log N) quadtree for instant pointer hit testing even with 1,000+ nodes.
  const hitIndex = useMemo(() => {
    return quadtree<LayoutNode>()
      .x((d) => d.x)
      .y((d) => d.y)
      .addAll(layout.nodes);
  }, [layout]);

  // Pre-sorted label candidate list (priority: L1 domains, top lit L2, lit leaves, dormant buds).
  const labelOrder = useMemo(() => {
    return [...layout.nodes]
      .filter((n) => n.depth > 0)
      .sort((a, b) => {
        if (a.depth === 1 && b.depth !== 1) return -1;
        if (b.depth === 1 && a.depth !== 1) return 1;
        if (a.isLit !== b.isLit) return a.isLit ? -1 : 1;
        if (a.points !== b.points) return b.points - a.points;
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

  const computeFitTransform = useCallback((): ZoomTransform => {
    const rect = containerRef.current?.getBoundingClientRect();
    const width = rect && rect.width > 0 ? rect.width : sizeRef.current.width;
    const height = rect && rect.height > 0 ? rect.height : sizeRef.current.height;
    const rightReserve = 24;
    const leftPad = 48;
    const topPad = 96;
    const bottomPad = 76;
    const availW = Math.max(220, width - leftPad - rightReserve);
    const availH = Math.max(220, height - topPad - bottomPad);

    const k = clamp(Math.min(availW / layout.bounds.width, availH / layout.bounds.height), 0.2, 1.55);
    const centerX = (layout.bounds.minX + layout.bounds.maxX) * 0.5;
    const centerY = (layout.bounds.minY + layout.bounds.maxY) * 0.5;
    const targetScreenX = leftPad + availW * 0.5;
    const targetScreenY = topPad + availH * 0.52;

    return zoomIdentity.translate(targetScreenX - centerX * k, targetScreenY - centerY * k).scale(k);
  }, [layout.bounds]);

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
    (target: ZoomTransform, durationMs = 480) => {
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
      animateTo(computeFitTransform(), animate ? 520 : 0);
    },
    [animateTo, computeFitTransform],
  );

  const zoomBy = useCallback(
    (factor: number) => {
      const { width, height } = sizeRef.current;
      const current = transformRef.current;
      const nextK = clamp(current.k * factor, 0.18, 5.5);
      const cx = width * 0.5;
      const cy = height * 0.5;
      const ratio = nextK / current.k;
      const nextX = cx - (cx - current.x) * ratio;
      const nextY = cy - (cy - current.y) * ratio;
      animateTo(zoomIdentity.translate(nextX, nextY).scale(nextK), 280);
    },
    [animateTo],
  );

  const zoomToNode = useCallback(
    (nodeId: string) => {
      const targetNode = layout.byId.get(nodeId);
      if (!targetNode) return;
      const { width, height } = sizeRef.current;
      const rightReserve = 0;
      const cx = (width - rightReserve) * 0.5;
      const cy = height * 0.52;
      const targetK = clamp(Math.max(transformRef.current.k, targetNode.depth <= 1 ? 1.15 : 1.75), 0.75, 2.4);
      const next = zoomIdentity
        .translate(cx - targetNode.x * targetK, cy - targetNode.y * targetK)
        .scale(targetK);
      animateTo(next, 540);
    },
    [animateTo, layout.byId],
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
      const rootNode = layout.byId.get("root");
      if (rootNode) targets.push(rootNode);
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
      drawFrameRef.current(performance.now());
    };

    updateSize();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(updateSize);
    observer.observe(container);
    return () => observer.disconnect();
  }, []);

  // Attach d3-zoom for smooth wheel/pinch zoom + drag pan.
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;

    const behavior = zoom<HTMLCanvasElement, unknown>()
      .scaleExtent([0.18, 5.5])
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

    if (!didInitialFitRef.current) {
      didInitialFitRef.current = true;
      const initial = computeFitTransform();
      transformRef.current = initial;
      sel.call(behavior.transform, initial);
    }

    return () => {
      sel.on(".zoom", null);
    };
  }, [computeFitTransform]);

  // Refit smoothly when switching between Living Tree / Full Canopy or toggling the docked Dharma drawer.
  const lastDockedRef = useRef<boolean>(dharmaDocked);
  useEffect(() => {
    if (lastModeRef.current !== layout.mode || lastDockedRef.current !== dharmaDocked) {
      lastModeRef.current = layout.mode;
      lastDockedRef.current = dharmaDocked;
      // Wait a frame so the flex container reflects the new width before fitting.
      const raf = window.requestAnimationFrame(() => fitView(true));
      return () => window.cancelAnimationFrame(raf);
    }
    return undefined;
  }, [dharmaDocked, fitView, layout.mode]);

  // Core 60 FPS Canvas 2D renderer.
  const drawFrame = useCallback(
    (nowMs: number) => {
      const canvas = canvasRef.current;
      if (!canvas) return;
      const ctx = canvas.getContext("2d");
      if (!ctx) return;

      // Advance active camera easing animation if running.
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

      ctx.save();
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

      // --- Layer 0: Twilight Sanctuary / Sunlit Conservatory atmospheric backdrop ---
      const bgGrad = ctx.createRadialGradient(
        width * 0.5,
        height * 0.82,
        20,
        width * 0.5,
        height * 0.65,
        Math.max(width, height) * 0.85,
      );
      if (isDark) {
        bgGrad.addColorStop(0, "rgba(20, 48, 39, 0.72)");
        bgGrad.addColorStop(0.45, "#0b1412");
        bgGrad.addColorStop(1, "#070b0a");
      } else {
        bgGrad.addColorStop(0, "rgba(213, 232, 219, 0.78)");
        bgGrad.addColorStop(0.55, "#f3efe6");
        bgGrad.addColorStop(1, "#ebe6da");
      }
      ctx.fillStyle = bgGrad;
      ctx.fillRect(0, 0, width, height);

      // Ambient drifting firefly/spore motes in screen space (subtle, calm, skipped on reduced-motion).
      if (!reducedMotionRef.current) {
        const auraColors = [aura.primaryColor, aura.secondaryColor, aura.tertiaryColor];
        ctx.save();
        for (const mote of AMBIENT_MOTES) {
          const yFrac = (mote.ny - tSec * mote.speed) % 1;
          const sy = (yFrac < 0 ? yFrac + 1 : yFrac) * height;
          const sx = (mote.nx + Math.sin(tSec * 0.45 + mote.phase) * 0.018) * width;
          const twinkle = 0.25 + 0.35 * (0.5 + 0.5 * Math.sin(tSec * 1.4 + mote.phase));
          ctx.globalAlpha = isDark ? twinkle * 0.42 : twinkle * 0.22;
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

      // Compute visible world frustum with generous margin for instant culling.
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

      // --- Layer 1: Multi-layered iridescent Central Atma Aura & grounding roots ---
      const breath = reducedMotionRef.current ? 1 : 0.94 + 0.06 * Math.sin(tSec * 1.1);
      const auraCenterY = layout.crownY * 0.42;
      const auraRadius = Math.max(150, Math.min(340, layout.bounds.height * 0.36)) * breath;

      ctx.save();
      if (isDark) ctx.globalCompositeOperation = "lighter";
      const outerAura = ctx.createRadialGradient(0, auraCenterY, 8, 0, auraCenterY, auraRadius);
      outerAura.addColorStop(0, aura.dormant ? "rgba(100, 120, 110, 0.24)" : `${aura.primaryColor}38`);
      outerAura.addColorStop(0.42, aura.dormant ? "rgba(51, 65, 85, 0.12)" : `${aura.secondaryColor}22`);
      outerAura.addColorStop(0.75, aura.dormant ? "rgba(30, 41, 59, 0.04)" : `${aura.tertiaryColor}10`);
      outerAura.addColorStop(1, "rgba(0, 0, 0, 0)");
      ctx.fillStyle = outerAura;
      ctx.beginPath();
      ctx.arc(0, auraCenterY, auraRadius, 0, Math.PI * 2);
      ctx.fill();

      // Focused inner Atma Heart halo at (0, 0).
      const heartAura = ctx.createRadialGradient(0, 0, 2, 0, 0, 74 * breath);
      heartAura.addColorStop(0, aura.dormant ? "rgba(148, 163, 184, 0.35)" : `${aura.primaryColor}58`);
      heartAura.addColorStop(0.55, aura.dormant ? "rgba(71, 85, 105, 0.12)" : `${aura.secondaryColor}20`);
      heartAura.addColorStop(1, "rgba(0, 0, 0, 0)");
      ctx.fillStyle = heartAura;
      ctx.beginPath();
      ctx.arc(0, 0, 74 * breath, 0, Math.PI * 2);
      ctx.fill();
      ctx.restore();

      // Delicate organic roots anchoring the trunk heart into the conservatory floor.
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

      // Determine highlighted lineage (hovered or selected node + its ancestors).
      const focusNode =
        hoveredNodeRef.current ?? (selectedNodeId ? (layout.byId.get(selectedNodeId) ?? null) : null);
      const lineageSet = new Set<string>();
      if (focusNode) {
        lineageSet.add(focusNode.id);
        for (const anc of focusNode.ancestorIds) lineageSet.add(anc);
      }

      // --- Layer 2: Organic tapered bark & glowing luminous sap veins ---
      ctx.lineCap = "round";
      ctx.lineJoin = "round";
      const isMacro = k < 0.55;

      for (const edge of layout.edges) {
        const eMinX = Math.min(edge.x1, edge.cx1, edge.cx2, edge.x2);
        const eMaxX = Math.max(edge.x1, edge.cx1, edge.cx2, edge.x2);
        const eMinY = Math.min(edge.y1, edge.cy1, edge.cy2, edge.y2);
        const eMaxY = Math.max(edge.y1, edge.cy1, edge.cy2, edge.y2);
        if (eMaxX < viewMinX || eMinX > viewMaxX || eMaxY < viewMinY || eMinY > viewMaxY) continue;

        const onLineage = lineageSet.has(edge.targetId);
        const palette = domainPalette(edge.category);

        // At macro zoom, skip faint dormant deep twigs to keep the silhouette regal and crisp.
        if (isMacro && edge.depth >= 3 && !edge.isLit && !onLineage) continue;

        if (edge.depth === 1) {
          // Sculpted tapered bark ribbon for trunk & primary domain boughs.
          drawTaperedBranch(ctx, edge, barkColor, 10);
        } else {
          ctx.beginPath();
          ctx.moveTo(edge.x1, edge.y1);
          ctx.bezierCurveTo(edge.cx1, edge.cy1, edge.cx2, edge.cy2, edge.x2, edge.y2);
          ctx.strokeStyle = edge.isLit
            ? barkColor
            : isDark
              ? "rgba(28, 46, 40, 0.52)"
              : "rgba(96, 86, 74, 0.28)";
          ctx.lineWidth = edge.width;
          ctx.stroke();
        }

        // Luminous sap vein overlaid on lit limbs or active lineage!
        if (edge.isLit || onLineage) {
          const [r, g, b] = palette.rgb;
          ctx.beginPath();
          ctx.moveTo(edge.x1, edge.y1);
          ctx.bezierCurveTo(edge.cx1, edge.cy1, edge.cx2, edge.cy2, edge.x2, edge.y2);
          const sapAlpha = onLineage
            ? isDark
              ? 0.92
              : 0.85
            : edge.depth === 1
              ? isDark
                ? 0.52
                : 0.45
              : isDark
                ? 0.44
                : 0.36;
          ctx.strokeStyle = `rgba(${r}, ${g}, ${b}, ${sapAlpha})`;
          ctx.lineWidth = Math.max(0.95, edge.width * (onLineage ? 0.52 : 0.34));
          ctx.stroke();
        }
      }

      // --- Layer 3A: Pre-rendered radial glow sprites (NO ctx.shadowBlur!) ---
      ctx.save();
      if (isDark) ctx.globalCompositeOperation = "lighter";
      for (const node of layout.nodes) {
        if (node.depth === 0) continue;
        if (node.x < viewMinX || node.x > viewMaxX || node.y < viewMinY || node.y > viewMaxY) continue;
        if (
          !node.isLit &&
          node.activeTasks === 0 &&
          node.id !== selectedNodeId &&
          node.id !== hoveredNodeRef.current?.id
        ) {
          continue;
        }

        const palette = domainPalette(node.category);
        const sprite = getGlowSprite(palette, theme, node.hasVerified);
        if (!sprite) continue;

        const isFocused = node.id === selectedNodeId || node.id === hoveredNodeRef.current?.id;
        let alpha = 0.26;
        if (node.isLit) {
          if (node.recency === "hot") {
            const phase = seededJitter(node.id, 19) * Math.PI;
            const pulse = reducedMotionRef.current
              ? 0.94
              : 0.86 + 0.14 * (0.5 + 0.5 * Math.sin(tSec * 2.2 + phase));
            alpha = pulse;
          } else if (node.recency === "warm") {
            alpha = 0.82;
          } else {
            alpha = 0.62;
          }
        } else if (node.activeTasks > 0) {
          alpha = 0.34;
        }
        if (isFocused) alpha = Math.min(1, alpha + 0.25);

        const glowDiameter = node.radius * (node.hasVerified ? 6.4 : 5.4) * (isFocused ? 1.18 : 1);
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

      // --- Layer 3B: Pointed botanical leaves, dormant buds, Dokim verified stars & Atma Heart ---
      for (const node of layout.nodes) {
        if (node.x < viewMinX || node.x > viewMaxX || node.y < viewMinY || node.y > viewMaxY) continue;

        const isSelected = node.id === selectedNodeId;
        const isHovered = node.id === hoveredNodeRef.current?.id;

        if (node.kind === "root") {
          // Luminous Atma Heart orb at trunk base (0, 0).
          const heartR = node.radius * (isHovered || isSelected ? 1.14 : 1);
          const heartGrad = ctx.createRadialGradient(-3, -4, 1, 0, 0, heartR);
          if (aura.dormant) {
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
          ctx.arc(0, 0, heartR + 3.2, 0, Math.PI * 2);
          ctx.strokeStyle = isDark ? "rgba(237, 243, 238, 0.35)" : "rgba(22, 32, 28, 0.25)";
          ctx.lineWidth = 1.1;
          ctx.stroke();
          continue;
        }

        const palette = domainPalette(node.category);
        const [r, g, b] = palette.rgb;
        const [cr, cg, cb] = palette.coreRgb;
        const leafScale = isHovered || isSelected ? 1.18 : 1;
        const radius = node.radius * leafScale;

        // Delicate outer ring for Dokim-verified leaves or selected/hovered state.
        if (node.hasVerified || isSelected || isHovered) {
          ctx.beginPath();
          ctx.arc(node.x, node.y, radius * (isSelected ? 1.65 : 1.42), 0, Math.PI * 2);
          ctx.strokeStyle =
            isSelected || isHovered
              ? isDark
                ? `rgba(${cr}, ${cg}, ${cb}, 0.88)`
                : `rgba(${r}, ${g}, ${b}, 0.92)`
              : isDark
                ? `rgba(${cr}, ${cg}, ${cb}, 0.42)`
                : `rgba(${r}, ${g}, ${b}, 0.55)`;
          ctx.lineWidth = isSelected ? 1.6 / Math.sqrt(k) : 1.05 / Math.sqrt(k);
          ctx.stroke();
        }

        // Draw pointed botanical leaf blade oriented along branch tangent.
        ctx.save();
        ctx.translate(node.x, node.y);
        ctx.rotate(node.angle);

        const length = radius * 2.35;
        const halfWidth = radius * 0.82;
        traceLeafPath(ctx, length, halfWidth);

        if (node.isLit) {
          const leafGrad = ctx.createLinearGradient(-length * 0.35, 0, length * 0.65, 0);
          if (isDark) {
            leafGrad.addColorStop(0, palette.deep);
            leafGrad.addColorStop(0.45, palette.base);
            leafGrad.addColorStop(1, palette.core);
          } else {
            leafGrad.addColorStop(0, palette.deep);
            leafGrad.addColorStop(0.55, palette.base);
            leafGrad.addColorStop(1, palette.base);
          }
          ctx.fillStyle = leafGrad;
          ctx.fill();

          // Subtle midrib vein inside larger lit leaves.
          if (radius >= 6.5) {
            ctx.beginPath();
            ctx.moveTo(-length * 0.25, 0);
            ctx.lineTo(length * 0.42, 0);
            ctx.strokeStyle = isDark ? `rgba(${cr}, ${cg}, ${cb}, 0.48)` : "rgba(255, 255, 255, 0.55)";
            ctx.lineWidth = 0.85;
            ctx.stroke();
          }

          // Crisp 4-point inner star filament for Dokim-verified mastery!
          if (node.hasVerified) {
            drawVerifiedStar(ctx, Math.max(2.6, radius * 0.48), isDark ? "#ffffff" : "#fefce8");
          }
        } else if (node.activeTasks > 0) {
          // Expectant bud: an active task awaits check-in on this branch.
          ctx.fillStyle = isDark ? `rgba(${r}, ${g}, ${b}, 0.28)` : `rgba(${r}, ${g}, ${b}, 0.24)`;
          ctx.fill();
          ctx.strokeStyle = isDark ? `rgba(${cr}, ${cg}, ${cb}, 0.72)` : `rgba(${r}, ${g}, ${b}, 0.85)`;
          ctx.lineWidth = 1.15;
          ctx.stroke();
        } else {
          // Delicate dormant bud.
          ctx.fillStyle = isDark ? `rgba(${r}, ${g}, ${b}, 0.26)` : `rgba(${r}, ${g}, ${b}, 0.34)`;
          ctx.fill();
          ctx.strokeStyle = isDark ? "rgba(214, 232, 224, 0.16)" : "rgba(22, 36, 28, 0.18)";
          ctx.lineWidth = 0.7;
          ctx.stroke();
        }

        ctx.restore();
      }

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

          // Luminous motes rising along the cubic Bézier ancestry path (first 55% of pulse).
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
              const pal = domainPalette(edge.category);
              ctx.beginPath();
              ctx.arc(pos.x, pos.y, 4.2 - moteIdx * 0.7, 0, Math.PI * 2);
              ctx.fillStyle = pal.core;
              ctx.globalAlpha = (1 - localP * 0.35) * 0.92;
              ctx.fill();
            }
          }

          // Two staggered expanding luminous ripple rings at each illuminated leaf!
          for (const target of activePulse.targets) {
            const pal = domainPalette(target.category);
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

      ctx.restore(); // Exit world space -> back to screen space for razor-sharp labels!

      // --- Layer 5: 3-Tier Semantic Zoom Labels with Screen-Space Collision Culling ---
      const placed: LabelRect[] = [];
      const candidates: LayoutNode[] = [];
      const seenCandidates = new Set<string>();

      const pushCandidate = (node: LayoutNode | null | undefined) => {
        if (!node || node.depth === 0 || seenCandidates.has(node.id)) return;
        seenCandidates.add(node.id);
        candidates.push(node);
      };

      // Priority 1: Hovered & selected nodes always claim label space first.
      pushCandidate(hoveredNodeRef.current);
      if (selectedNodeId) pushCandidate(layout.byId.get(selectedNodeId));

      // Priority 2: L1 domain boughs at every zoom tier.
      for (const node of labelOrder) {
        if (node.depth === 1) pushCandidate(node);
      }

      // Priority 3 (Mid & Micro): Lineage of focused node + top active L2 fields.
      if (k >= 0.55) {
        if (focusNode) {
          for (const ancId of focusNode.ancestorIds) {
            pushCandidate(layout.byId.get(ancId));
          }
        }
        let l2Added = 0;
        for (const node of labelOrder) {
          if (node.depth === 2 && (node.isLit || node.activeTasks > 0 || layout.litNodeCount === 0)) {
            pushCandidate(node);
            l2Added += 1;
            if (k < 1.3 && l2Added >= 18) break;
          }
        }
      }

      // Priority 4 (Micro): Individual leaf details & remaining visible nodes (collision-culled).
      if (k >= 1.3) {
        for (const node of labelOrder) {
          pushCandidate(node);
        }
      }

      ctx.save();
      ctx.textBaseline = "middle";
      ctx.textAlign = "center";

      for (const node of candidates) {
        const sx = node.x * k + transform.x;
        const sy = node.y * k + transform.y;
        if (sx < -40 || sx > width + 40 || sy < -30 || sy > height + 30) continue;

        const isL1 = node.depth === 1;
        const isFocused = node.id === selectedNodeId || node.id === hoveredNodeRef.current?.id;
        const showPoints = (k >= 1.3 || isL1 || isFocused) && node.points > 0;
        const labelText = node.name.length > 26 ? `${node.name.slice(0, 25)}…` : node.name;
        const pointsText = showPoints ? ` ${Math.round(node.points)}` : "";

        const fontSize = isL1 ? 13 : isFocused ? 12 : 11;
        const fontFamily = isL1
          ? '"Fraunces", "Iowan Old Style", Georgia, serif'
          : '"Plus Jakarta Sans", -apple-system, BlinkMacSystemFont, sans-serif';
        ctx.font = `${isL1 || isFocused ? 600 : 500} ${fontSize}px ${fontFamily}`;

        const textW = ctx.measureText(labelText + pointsText).width;
        const padX = isL1 ? 9 : 7;
        const boxH = fontSize + 8;
        const boxW = textW + padX * 2;
        const offsetY = Math.max(14, node.radius * k + 12);
        const boxX = sx - boxW * 0.5;
        const boxY = sy - offsetY - boxH * 0.5;

        const rect: LabelRect = { x: boxX - 3, y: boxY - 2, w: boxW + 6, h: boxH + 4 };
        if (!isFocused && placed.some((r) => rectsOverlap(r, rect))) {
          continue;
        }
        placed.push(rect);

        const pal = domainPalette(node.category);

        // Frosted twilight pill behind label for effortless legibility against branches & glow.
        ctx.fillStyle = isDark
          ? isFocused
            ? "rgba(14, 26, 23, 0.92)"
            : "rgba(9, 15, 14, 0.74)"
          : isFocused
            ? "rgba(255, 253, 248, 0.96)"
            : "rgba(251, 249, 243, 0.84)";
        ctx.strokeStyle = isFocused
          ? pal.base
          : isL1
            ? isDark
              ? `${pal.base}48`
              : `${pal.base}66`
            : isDark
              ? "rgba(214, 232, 224, 0.1)"
              : "rgba(22, 36, 28, 0.1)";
        ctx.lineWidth = isFocused ? 1.2 : 0.8;

        const pillR = boxH * 0.5;
        ctx.beginPath();
        ctx.roundRect(boxX, boxY, boxW, boxH, pillR);
        ctx.fill();
        ctx.stroke();

        const textCenterY = boxY + boxH * 0.5;
        if (showPoints) {
          const nameW = ctx.measureText(labelText).width;
          const ptsW = ctx.measureText(pointsText).width;
          const startX = sx - (nameW + ptsW) * 0.5;
          ctx.textAlign = "left";
          ctx.fillStyle = isDark ? (node.isLit || isL1 ? "#edf3ee" : "#99aba2") : "#16201c";
          ctx.fillText(labelText, startX, textCenterY);
          ctx.fillStyle = isDark ? pal.core : pal.deep;
          ctx.font = `600 ${fontSize - 1}px "JetBrains Mono", ui-monospace, monospace`;
          ctx.fillText(pointsText, startX + nameW, textCenterY);
          ctx.textAlign = "center";
        } else {
          ctx.fillStyle = isDark ? (node.isLit || isL1 ? "#edf3ee" : "#99aba2") : "#16201c";
          ctx.fillText(labelText, sx, textCenterY);
        }
      }

      ctx.restore();
      ctx.restore();
    },
    [aura, labelOrder, layout, selectedNodeId, theme],
  );

  drawFrameRef.current = drawFrame;

  // Run smooth 60 FPS animation loop when visible & motion is enabled; render on demand otherwise.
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
      // Do not flash tooltips while actively dragging.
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
      if (dist > 6) return; // User was panning, not clicking a leaf.

      const { node } = findNodeAtPointer(event.clientX, event.clientY);
      onSelectNode(node);
    },
    [findNodeAtPointer, onSelectNode],
  );

  const tooltipStyle = useMemo(() => {
    if (!hoverState) return undefined;
    const tipW = 248;
    const tipH = 112;
    const left = clamp(hoverState.screenX + 16, 12, Math.max(12, viewportSize.width - tipW - 12));
    const top = clamp(hoverState.screenY - tipH - 12, 12, Math.max(12, viewportSize.height - tipH - 12));
    return { left, top };
  }, [hoverState, viewportSize.height, viewportSize.width]);

  const hoverPalette = hoverState ? domainPalette(hoverState.node.category) : null;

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
      />

      {hoverState && hoverPalette && tooltipStyle && (
        <div
          role="tooltip"
          className="pointer-events-none absolute z-20 w-60 rounded-xl border px-3.5 py-2.5 shadow-2xl transition-opacity duration-150"
          style={{
            ...tooltipStyle,
            background:
              theme === "dark"
                ? "var(--surface-glass, rgba(14, 23, 21, 0.9))"
                : "var(--surface-glass, rgba(255, 253, 248, 0.94))",
            borderColor:
              theme === "dark"
                ? "var(--border-hover, rgba(214, 232, 224, 0.22))"
                : "var(--border-hover, rgba(22, 36, 28, 0.2))",
            backdropFilter: "blur(16px)",
            color: theme === "dark" ? "var(--ink-primary, #edf3ee)" : "var(--ink-primary, #16201c)",
          }}
        >
          <div className="flex items-center justify-between gap-2">
            <span className="inline-flex items-center gap-1.5 text-[11px] font-medium tracking-wide uppercase opacity-80">
              <span className="h-2 w-2 rounded-full" style={{ backgroundColor: hoverPalette.base }} />
              {hoverState.node.kind === "root" ? "Atma Heart" : hoverPalette.label}
            </span>
            <span
              className="text-xs font-semibold tabular-nums"
              style={{
                fontFamily: "var(--font-mono, ui-monospace, monospace)",
                color: theme === "dark" ? hoverPalette.core : hoverPalette.deep,
              }}
            >
              {Math.round(hoverState.node.points)} pts
            </span>
          </div>

          <div
            className="mt-0.5 truncate text-sm font-semibold"
            style={{ fontFamily: "var(--font-display, Georgia, serif)" }}
          >
            {hoverState.node.name}
          </div>

          <div
            className="mt-1.5 flex flex-wrap items-center gap-x-2.5 gap-y-0.5 text-[11px]"
            style={{
              color: theme === "dark" ? "var(--ink-secondary, #99aba2)" : "var(--ink-secondary, #4c5e56)",
            }}
          >
            {hoverState.node.verifiedPoints > 0 && (
              <span style={{ color: theme === "dark" ? "#a7f3d0" : "#065f46" }}>
                ★ {Math.round(hoverState.node.verifiedPoints)} verified
              </span>
            )}
            {hoverState.node.unverifiedPoints > 0 && (
              <span>{Math.round(hoverState.node.unverifiedPoints)} unverified</span>
            )}
            {hoverState.node.activeTasks > 0 && (
              <span>
                {hoverState.node.activeTasks} active {hoverState.node.activeTasks === 1 ? "task" : "tasks"}
              </span>
            )}
            <span>{formatPracticeAgo(hoverState.node.lastCompletedAt)}</span>
          </div>
        </div>
      )}
    </div>
  );
});
