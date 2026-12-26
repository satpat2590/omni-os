import { zoomIdentity } from "d3-zoom";
import { describe, expect, it } from "vitest";
import {
  buildActivePulse,
  computeFitTransform,
  computeScaleBounds,
  computeZoomByTransform,
  computeZoomToNodeTransform,
  MINIMAP_H,
  MINIMAP_W,
  minimapPointToPanTransform,
  PULSE_DURATION_MS,
  stepCameraAnim,
} from "./treeCamera";
import {
  buildHitIndex,
  findNodeAtScreenPoint,
  queryViewportNodes,
  resolveDoubleClickAction,
} from "./treeHitTest";
import type { LayoutEdge, LayoutNode, TreeLayout } from "./treeLayout";

function makeNode(overrides: Partial<LayoutNode> & Pick<LayoutNode, "id" | "x" | "y">): LayoutNode {
  return {
    tagId: null,
    parentId: null,
    name: overrides.id,
    kind: "tag",
    category: "physical",
    path: overrides.id,
    pathSegments: [overrides.id],
    depth: 1,
    catalogDepth: overrides.depth ?? 1,
    points: 0,
    verifiedPoints: 0,
    selfVerifiedPoints: 0,
    unverifiedPoints: 0,
    completedTasks: 0,
    verifiedCompletions: 0,
    activeTasks: 0,
    lastCompletedAt: null,
    recency: "none",
    isLit: false,
    hasVerified: false,
    isLeaf: true,
    directChildCount: 0,
    totalDescendantCount: 0,
    litDescendantCount: 0,
    hiddenChildren: 0,
    isCluster: false,
    isRosetteLeaf: false,
    rosetteCenterId: null,
    ancestorIds: [],
    angle: 0,
    radius: 8,
    ...overrides,
  };
}

function makeEdge(id: string, sourceId: string, targetId: string, depth: number): LayoutEdge {
  return {
    id,
    sourceId,
    targetId,
    category: "physical",
    depth,
    x1: 0,
    y1: 0,
    cx1: 10,
    cy1: 10,
    cx2: 20,
    cy2: 20,
    x2: 30,
    y2: 30,
    minX: 0,
    minY: 0,
    maxX: 30,
    maxY: 30,
    width: 2,
    widthStart: 3,
    widthEnd: 1,
    isLit: true,
    hasVerified: false,
    points: 0,
    isRosetteEdge: false,
  };
}

function makeLayout(nodes: LayoutNode[], edges: LayoutEdge[] = []): TreeLayout {
  const byId = new Map<string, LayoutNode>();
  const byTagId = new Map<number, LayoutNode>();
  const byCategory = new Map<string, LayoutNode>();
  for (const node of nodes) {
    byId.set(node.id, node);
    if (node.tagId !== null) byTagId.set(node.tagId, node);
    if (node.depth === 1) byCategory.set(node.category.toLowerCase(), node);
  }
  const focusNode = byId.get("root") ?? nodes[0];
  if (!focusNode) {
    throw new Error("makeLayout requires at least one node");
  }
  return {
    mode: "full",
    focusRootId: "root",
    focusNode,
    nodes,
    edges,
    crowns: [],
    byId,
    byTagId,
    byCategory,
    bounds: { minX: -200, maxX: 200, minY: -100, maxY: 100, width: 400, height: 200 },
    maxDepth: 2,
    totalCatalogNodes: nodes.length,
    scopeCatalogNodes: nodes.length,
    collapsedNodeCount: 0,
    crownY: -50,
    litNodeCount: 0,
  };
}

describe("treeCamera", () => {
  it("clamps scale bounds across small and 10k-scale layouts", () => {
    const small = computeScaleBounds({
      minX: -100,
      maxX: 100,
      minY: -100,
      maxY: 100,
      width: 200,
      height: 200,
    });
    expect(small.minK).toBe(0.18);
    expect(small.maxK).toBe(5.5);

    const huge = computeScaleBounds({
      minX: -5000,
      maxX: 5000,
      minY: -5000,
      maxY: 5000,
      width: 10000,
      height: 10000,
    });
    expect(huge.minK).toBe(0.04);
    expect(huge.maxK).toBe(16);
  });

  it("centers layout bounds inside the padded viewport when fitting", () => {
    const bounds = { minX: -200, maxX: 200, minY: -100, maxY: 100, width: 400, height: 200 };
    const viewport = { width: 800, height: 600 };
    const fit = computeFitTransform(bounds, viewport, 0.1);
    const [sx, sy] = fit.apply([0, 0]);
    const availW = 800 - 48 - 36;
    const availH = 600 - 112 - 76;
    expect(sx).toBeCloseTo(48 + availW * 0.5, 5);
    expect(sy).toBeCloseTo(112 + availH * 0.52, 5);
    expect(fit.k).toBeLessThanOrEqual(1.55);
  });

  it("preserves viewport center and clamps scale when zooming by a factor", () => {
    const viewport = { width: 1000, height: 800 };
    const initial = zoomIdentity.translate(200, 150).scale(1.2);
    const [worldBeforeX, worldBeforeY] = initial.invert([500, 400]);

    const zoomed = computeZoomByTransform(initial, viewport, 1.5, { minK: 0.2, maxK: 4 });
    const [worldAfterX, worldAfterY] = zoomed.invert([500, 400]);
    expect(zoomed.k).toBeCloseTo(1.8, 5);
    expect(worldAfterX).toBeCloseTo(worldBeforeX, 5);
    expect(worldAfterY).toBeCloseTo(worldBeforeY, 5);

    const clamped = computeZoomByTransform(zoomed, viewport, 100, { minK: 0.2, maxK: 4 });
    expect(clamped.k).toBe(4);
  });

  it("centers on target node with depth-appropriate minimum zoom", () => {
    const viewport = { width: 900, height: 700 };
    const l1 = makeNode({ id: "l1", x: 120, y: -40, depth: 1 });
    const l2 = makeNode({ id: "l2", x: -60, y: 80, depth: 2 });

    const t1 = computeZoomToNodeTransform(zoomIdentity, l1, viewport, 8);
    expect(t1.k).toBe(1.15);
    expect(t1.apply([l1.x, l1.y])[0]).toBeCloseTo(450, 5);
    expect(t1.apply([l1.x, l1.y])[1]).toBeCloseTo(700 * 0.52, 5);

    const t2 = computeZoomToNodeTransform(zoomIdentity, l2, viewport, 8);
    expect(t2.k).toBe(1.75);
  });

  it("steps cubic ease-out camera animations and reports done at t >= 1", () => {
    const anim = {
      from: zoomIdentity,
      to: zoomIdentity.translate(100, 200).scale(2),
      startMs: 1000,
      durationMs: 500,
    };

    const start = stepCameraAnim(anim, 1000);
    expect(start.done).toBe(false);
    expect(start.transform.k).toBeCloseTo(1, 5);

    const mid = stepCameraAnim(anim, 1250);
    expect(mid.done).toBe(false);
    expect(mid.transform.k).toBeCloseTo(1.875, 5);
    expect(mid.transform.x).toBeCloseTo(87.5, 5);
    expect(mid.transform.y).toBeCloseTo(175, 5);

    const end = stepCameraAnim(anim, 1600);
    expect(end.done).toBe(true);
    expect(end.transform.k).toBe(2);
    expect(end.transform.x).toBe(100);
    expect(end.transform.y).toBe(200);
  });

  it("maps minimap center back to the layout world center", () => {
    const bounds = { minX: -200, maxX: 200, minY: -100, maxY: 100, width: 400, height: 200 };
    const viewport = { width: 800, height: 600 };
    const next = minimapPointToPanTransform(MINIMAP_W * 0.5, MINIMAP_H * 0.5, bounds, viewport, 2);
    expect(next.k).toBe(2);
    expect(next.apply([0, 0])).toEqual([400, 300]);
  });

  it("builds pulses by tagIds, category fallback, and focus fallback with sorted lineage edges", () => {
    const root = makeNode({ id: "root", kind: "root", x: 0, y: 0, depth: 0 });
    const l1 = makeNode({
      id: "physical",
      parentId: "root",
      x: 10,
      y: -10,
      depth: 1,
      category: "physical",
      ancestorIds: ["root"],
    });
    const leaf = makeNode({
      id: "physical/run",
      tagId: 42,
      parentId: "physical",
      x: 20,
      y: -20,
      depth: 2,
      category: "physical",
      ancestorIds: ["physical", "root"],
    });
    const e1 = makeEdge("e1", "root", "physical", 1);
    const e2 = makeEdge("e2", "physical", "physical/run", 2);
    const layout = makeLayout([root, l1, leaf], [e1, e2]);
    const edgeByTargetId = new Map([
      ["physical", e1],
      ["physical/run", e2],
    ]);

    const byTag = buildActivePulse({ id: 1, tagIds: [42], category: null }, layout, edgeByTargetId, 500);
    expect(byTag.durationMs).toBe(PULSE_DURATION_MS);
    expect(byTag.targets.map((n) => n.id)).toEqual(["physical/run"]);
    expect(byTag.pathEdges.map((e) => e.id)).toEqual(["e1", "e2"]);

    const byCat = buildActivePulse(
      { id: 2, tagIds: [999], category: " Physical " },
      layout,
      edgeByTargetId,
      500,
    );
    expect(byCat.targets.map((n) => n.id)).toEqual(["physical"]);

    const fallback = buildActivePulse(
      { id: 3, tagIds: [], category: "unknown" },
      layout,
      edgeByTargetId,
      500,
    );
    expect(fallback.targets.map((n) => n.id)).toEqual(["root"]);
  });
});

describe("treeHitTest", () => {
  it("culls nodes outside the viewport frustum and clears previous output contents", () => {
    const inside = makeNode({ id: "in", x: 10, y: 20 });
    const outside = makeNode({ id: "out", x: 500, y: 500 });
    const qt = buildHitIndex([inside, outside]);
    const out: LayoutNode[] = [outside];

    queryViewportNodes(qt, -50, -50, 50, 50, out);
    expect(out.map((n) => n.id)).toEqual(["in"]);
  });

  it("finds nodes in screen space across pan/zoom transforms and returns null outside radius", () => {
    const target = makeNode({ id: "target", x: 100, y: 50 });
    const qt = buildHitIndex([target]);
    const transform = zoomIdentity.translate(40, -10).scale(2);
    const [sx, sy] = transform.apply([target.x, target.y]);

    expect(findNodeAtScreenPoint(qt, transform, sx + 5, sy - 5)?.id).toBe("target");
    expect(findNodeAtScreenPoint(qt, transform, sx + 120, sy + 120)).toBeNull();
  });

  it("resolves double-click actions for empty canvas, hearts, parents, clusters, and leaves", () => {
    const heart = makeNode({ id: "root", kind: "root", x: 0, y: 0, depth: 0 });
    const parent = makeNode({ id: "p", x: 10, y: 10, directChildCount: 2 });
    const cluster = makeNode({ id: "c", x: 20, y: 20, hiddenChildren: 5 });
    const leaf = makeNode({ id: "l", x: 30, y: 30 });

    expect(resolveDoubleClickAction(null, "root")).toEqual({ kind: "zoomIn" });
    expect(resolveDoubleClickAction(heart, "root")).toEqual({ kind: "noop" });
    expect(resolveDoubleClickAction(heart, "physical")).toEqual({ kind: "stepUp" });
    expect(resolveDoubleClickAction(parent, "root")).toEqual({ kind: "drillDown", nodeId: "p" });
    expect(resolveDoubleClickAction(cluster, "root")).toEqual({ kind: "drillDown", nodeId: "c" });
    expect(resolveDoubleClickAction(leaf, "root")).toEqual({ kind: "zoomToNode", nodeId: "l" });
  });
});
