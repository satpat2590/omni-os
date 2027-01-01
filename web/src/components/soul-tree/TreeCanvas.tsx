import { select } from "d3-selection";
import { type D3ZoomEvent, type ZoomBehavior, type ZoomTransform, zoom, zoomIdentity } from "d3-zoom";
import { forwardRef, useCallback, useEffect, useImperativeHandle, useMemo, useRef, useState } from "react";
import type { SoulTreePulse } from "../../screens/SoulTree";
import { type AtmaAura, type DomainPalette, domainPalette } from "../../theme/domains";
import {
  type ActivePulse,
  buildActivePulse,
  type CameraAnim,
  computeFitTransform,
  computeScaleBounds,
  computeTooltipPosition,
  computeZoomByTransform,
  computeZoomToNodeTransform,
  MINIMAP_H,
  MINIMAP_W,
  minimapPointToPanTransform,
  prefersReducedMotion,
  stepCameraAnim,
  type ViewportSize,
} from "./treeCamera";
import { buildMinimapBackdrop, drawTreeFrame } from "./treeDraw";
import { buildHitIndex, findNodeAtScreenPoint, resolveDoubleClickAction } from "./treeHitTest";
import { formatCompactCount, formatRecency } from "./treeIndex";
import type { LayoutEdge, LayoutNode, TreeLayout } from "./treeLayout";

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
  /** Nodes joined to the selected one across categories (see ``linkedNodeIds``). */
  homeLinkIds?: readonly string[];
  onSelectNode: (node: LayoutNode | null) => void;
  onDrillDown?: (nodeId: string) => void;
  onStepUp?: () => void;
  pulseSignal?: SoulTreePulse | null;
  dharmaDocked?: boolean;
  inspectorOpen?: boolean;
}

const NO_LINKS: readonly string[] = [];

interface HoverState {
  node: LayoutNode;
  screenX: number;
  screenY: number;
}

export const TreeCanvas = forwardRef<TreeCanvasHandle, TreeCanvasProps>(function TreeCanvas(
  {
    layout,
    aura,
    theme,
    selectedNodeId,
    homeLinkIds = NO_LINKS,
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
  const sizeRef = useRef<ViewportSize>({ width: 960, height: 680 });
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
  const [viewportSize, setViewportSize] = useState<ViewportSize>({ width: 960, height: 680 });

  const hitIndex = useMemo(() => buildHitIndex(layout.nodes), [layout]);

  const paletteCache = useMemo(() => {
    const map = new Map<string, DomainPalette>();
    for (const node of layout.nodes) {
      if (!map.has(node.category)) {
        map.set(node.category, domainPalette(node.category));
      }
    }
    return map;
  }, [layout]);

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

  const scaleBounds = useMemo(() => computeScaleBounds(layout.bounds), [layout.bounds]);

  const getFitTransform = useCallback((): ZoomTransform => {
    const rect = containerRef.current?.getBoundingClientRect();
    const viewport: ViewportSize = {
      width: rect && rect.width > 0 ? rect.width : sizeRef.current.width,
      height: rect && rect.height > 0 ? rect.height : sizeRef.current.height,
    };
    return computeFitTransform(layout.bounds, viewport, scaleBounds.minK);
  }, [layout.bounds, scaleBounds.minK]);

  const getFitTransformRef = useRef(getFitTransform);
  getFitTransformRef.current = getFitTransform;

  useEffect(() => {
    fitKRef.current = Math.max(0.05, getFitTransform().k);
  }, [getFitTransform]);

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
      animateTo(getFitTransformRef.current(), animate ? 480 : 0);
    },
    [animateTo],
  );

  const zoomBy = useCallback(
    (factor: number) => {
      const next = computeZoomByTransform(transformRef.current, sizeRef.current, factor, scaleBounds);
      animateTo(next, 260);
    },
    [animateTo, scaleBounds],
  );

  const zoomToNode = useCallback(
    (nodeId: string) => {
      const targetNode = layout.byId.get(nodeId);
      if (!targetNode) return;
      const next = computeZoomToNodeTransform(
        transformRef.current,
        targetNode,
        sizeRef.current,
        scaleBounds.maxK,
      );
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
    pulseRef.current = buildActivePulse(pulseSignal, layout, edgeByTargetId, performance.now());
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
      fitKRef.current = Math.max(0.05, getFitTransformRef.current().k);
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
      const initial = getFitTransformRef.current();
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

  const drawFrame = useCallback(
    (nowMs: number) => {
      const canvas = canvasRef.current;
      if (!canvas) return;

      const anim = animRef.current;
      if (anim) {
        const { transform, done } = stepCameraAnim(anim, nowMs);
        transformRef.current = transform;
        if (zoomBehaviorRef.current) {
          select(canvas).call(zoomBehaviorRef.current.transform, transform);
        }
        if (done) animRef.current = null;
      }

      const { pulseExpired } = drawTreeFrame({
        canvas,
        minimapCanvas: minimapRef.current,
        minimapBackdrop,
        layout,
        aura,
        theme,
        selectedNodeId,
        homeLinkIds,
        hoveredNode: hoveredNodeRef.current,
        activePulse: pulseRef.current,
        hitIndex,
        paletteCache,
        labelOrder,
        directChildrenByParentId,
        transform: transformRef.current,
        width: sizeRef.current.width,
        height: sizeRef.current.height,
        fitK: fitKRef.current,
        reducedMotion: reducedMotionRef.current,
        nowMs,
        visibleNodesScratch: visibleNodesScratchRef.current,
      });

      if (pulseExpired) {
        pulseRef.current = null;
      }
    },
    [
      aura,
      directChildrenByParentId,
      hitIndex,
      homeLinkIds,
      labelOrder,
      layout,
      minimapBackdrop,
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

  const findNodeAtPointer = useCallback(
    (clientX: number, clientY: number): { node: LayoutNode | null; sx: number; sy: number } => {
      const canvas = canvasRef.current;
      if (!canvas) return { node: null, sx: 0, sy: 0 };
      const rect = canvas.getBoundingClientRect();
      const sx = clientX - rect.left;
      const sy = clientY - rect.top;
      const hit = findNodeAtScreenPoint(hitIndex, transformRef.current, sx, sy);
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
      const action = resolveDoubleClickAction(node, layout.focusRootId);
      switch (action.kind) {
        case "zoomIn":
          zoomBy(1.45);
          break;
        case "stepUp":
          onStepUp?.();
          break;
        case "drillDown":
          onDrillDown?.(action.nodeId);
          break;
        case "zoomToNode":
          zoomToNode(action.nodeId);
          break;
        case "noop":
          break;
      }
    },
    [findNodeAtPointer, layout.focusRootId, onDrillDown, onStepUp, zoomBy, zoomToNode],
  );

  const handleMinimapClick = useCallback(
    (event: React.MouseEvent<HTMLCanvasElement>) => {
      const mini = minimapRef.current;
      if (!mini) return;
      const rect = mini.getBoundingClientRect();
      const next = minimapPointToPanTransform(
        event.clientX - rect.left,
        event.clientY - rect.top,
        layout.bounds,
        sizeRef.current,
        transformRef.current.k,
      );
      animateTo(next, 280);
    },
    [animateTo, layout.bounds],
  );

  const tooltipStyle = useMemo(() => {
    if (!hoverState) return undefined;
    return computeTooltipPosition(hoverState.screenX, hoverState.screenY, viewportSize);
  }, [hoverState, viewportSize]);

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
