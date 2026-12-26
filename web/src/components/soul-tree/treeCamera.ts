import { type ZoomTransform, zoomIdentity } from "d3-zoom";
import type { SoulTreePulse } from "../../screens/SoulTree";
import type { LayoutEdge, LayoutNode, TreeLayout } from "./treeLayout";

export interface CameraAnim {
  from: ZoomTransform;
  to: ZoomTransform;
  startMs: number;
  durationMs: number;
}

export interface ActivePulse {
  id: number;
  startMs: number;
  durationMs: number;
  targets: LayoutNode[];
  pathEdges: LayoutEdge[];
}

export interface ScaleBounds {
  minK: number;
  maxK: number;
}

export interface ViewportSize {
  width: number;
  height: number;
}

export interface MinimapProjection {
  s: number;
  ox: number;
  oy: number;
}

export const PULSE_DURATION_MS = 2200;
export const MINIMAP_W = 148;
export const MINIMAP_H = 104;
const MINIMAP_PAD = 10;

export function clamp(v: number, min: number, max: number): number {
  return Math.max(min, Math.min(max, v));
}

export function smoothstep(edge0: number, edge1: number, x: number): number {
  if (edge1 === edge0) return x >= edge1 ? 1 : 0;
  const t = clamp((x - edge0) / (edge1 - edge0), 0, 1);
  return t * t * (3 - 2 * t);
}

export function prefersReducedMotion(): boolean {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") return true;
  return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

export function computeScaleBounds(bounds: TreeLayout["bounds"]): ScaleBounds {
  const maxSpan = Math.max(bounds.width, bounds.height);
  const minK = clamp(260 / Math.max(400, maxSpan), 0.04, 0.18);
  const maxK = clamp(maxSpan / 220, 5.5, 16);
  return { minK, maxK };
}

export function computeFitTransform(
  bounds: TreeLayout["bounds"],
  viewport: ViewportSize,
  minK: number,
): ZoomTransform {
  const leftPad = 48;
  const rightPad = 36;
  const topPad = 112;
  const bottomPad = 76;
  const availW = Math.max(220, viewport.width - leftPad - rightPad);
  const availH = Math.max(220, viewport.height - topPad - bottomPad);

  const rawK = Math.min(availW / bounds.width, availH / bounds.height);
  const k = clamp(rawK, minK, 1.55);
  const centerX = (bounds.minX + bounds.maxX) * 0.5;
  const centerY = (bounds.minY + bounds.maxY) * 0.5;
  const targetScreenX = leftPad + availW * 0.5;
  const targetScreenY = topPad + availH * 0.52;

  return zoomIdentity.translate(targetScreenX - centerX * k, targetScreenY - centerY * k).scale(k);
}

export function computeZoomByTransform(
  current: ZoomTransform,
  viewport: ViewportSize,
  factor: number,
  scaleBounds: ScaleBounds,
): ZoomTransform {
  const nextK = clamp(current.k * factor, scaleBounds.minK, scaleBounds.maxK);
  const cx = viewport.width * 0.5;
  const cy = viewport.height * 0.5;
  const ratio = nextK / current.k;
  const nextX = cx - (cx - current.x) * ratio;
  const nextY = cy - (cy - current.y) * ratio;
  return zoomIdentity.translate(nextX, nextY).scale(nextK);
}

export function computeZoomToNodeTransform(
  current: ZoomTransform,
  targetNode: LayoutNode,
  viewport: ViewportSize,
  maxK: number,
): ZoomTransform {
  const cx = viewport.width * 0.5;
  const cy = viewport.height * 0.52;
  const desiredK = targetNode.depth <= 1 ? 1.15 : 1.75;
  const targetK = clamp(Math.max(current.k, desiredK), 0.75, Math.min(3.5, maxK));
  return zoomIdentity.translate(cx - targetNode.x * targetK, cy - targetNode.y * targetK).scale(targetK);
}

export function stepCameraAnim(anim: CameraAnim, nowMs: number): { transform: ZoomTransform; done: boolean } {
  const t = clamp((nowMs - anim.startMs) / anim.durationMs, 0, 1);
  const eased = 1 - (1 - t) ** 3;
  const nextK = anim.from.k + (anim.to.k - anim.from.k) * eased;
  const nextX = anim.from.x + (anim.to.x - anim.from.x) * eased;
  const nextY = anim.from.y + (anim.to.y - anim.from.y) * eased;
  return {
    transform: zoomIdentity.translate(nextX, nextY).scale(nextK),
    done: t >= 1,
  };
}

export function computeMinimapProjection(bounds: TreeLayout["bounds"]): MinimapProjection {
  const availW = MINIMAP_W - MINIMAP_PAD * 2;
  const availH = MINIMAP_H - MINIMAP_PAD * 2;
  const s = Math.min(availW / bounds.width, availH / bounds.height);
  const cx = (bounds.minX + bounds.maxX) * 0.5;
  const cy = (bounds.minY + bounds.maxY) * 0.5;
  const ox = MINIMAP_W * 0.5 - cx * s;
  const oy = MINIMAP_H * 0.5 - cy * s;
  return { s, ox, oy };
}

export function minimapPointToPanTransform(
  mx: number,
  my: number,
  bounds: TreeLayout["bounds"],
  viewport: ViewportSize,
  currentK: number,
): ZoomTransform {
  const { s, ox, oy } = computeMinimapProjection(bounds);
  const worldX = (mx - ox) / s;
  const worldY = (my - oy) / s;
  return zoomIdentity
    .translate(viewport.width * 0.5 - worldX * currentK, viewport.height * 0.5 - worldY * currentK)
    .scale(currentK);
}

export function buildActivePulse(
  pulseSignal: SoulTreePulse,
  layout: TreeLayout,
  edgeByTargetId: ReadonlyMap<string, LayoutEdge>,
  nowMs: number,
): ActivePulse {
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

  return {
    id: pulseSignal.id,
    startMs: nowMs,
    durationMs: PULSE_DURATION_MS,
    targets,
    pathEdges: [...edgeSet.values()].sort((a, b) => a.depth - b.depth),
  };
}

export function computeTooltipPosition(
  screenX: number,
  screenY: number,
  viewport: ViewportSize,
): { left: number; top: number } {
  const tipW = 264;
  const tipH = 132;
  const left = clamp(screenX + 16, 12, Math.max(12, viewport.width - tipW - 12));
  const top = clamp(screenY - tipH - 12, 12, Math.max(12, viewport.height - tipH - 12));
  return { left, top };
}
