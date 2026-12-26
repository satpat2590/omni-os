import { type Quadtree, type QuadtreeInternalNode, type QuadtreeLeaf, quadtree } from "d3-quadtree";
import type { ZoomTransform } from "d3-zoom";
import type { LayoutNode } from "./treeLayout";

export type DoubleClickAction =
  | { kind: "zoomIn" }
  | { kind: "stepUp" }
  | { kind: "noop" }
  | { kind: "drillDown"; nodeId: string }
  | { kind: "zoomToNode"; nodeId: string };

function isQuadtreeLeaf(
  node: QuadtreeInternalNode<LayoutNode> | QuadtreeLeaf<LayoutNode>,
): node is QuadtreeLeaf<LayoutNode> {
  return !("length" in node);
}

/** Build an O(log N) quadtree for both viewport frustum culling and pointer hit-testing. */
export function buildHitIndex(nodes: readonly LayoutNode[]): Quadtree<LayoutNode> {
  return quadtree<LayoutNode>()
    .x((d) => d.x)
    .y((d) => d.y)
    .addAll([...nodes]);
}

/** O(log N + K) quadtree viewport frustum query so 10,000-node trees only draw visible nodes. */
export function queryViewportNodes(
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

/** Pointer hit-testing via O(log N) quadtree lookup in screen coordinates. */
export function findNodeAtScreenPoint(
  qt: Quadtree<LayoutNode>,
  transform: ZoomTransform,
  sx: number,
  sy: number,
): LayoutNode | null {
  const [wx, wy] = transform.invert([sx, sy]);
  const searchRadius = Math.max(24 / transform.k, 16);
  return qt.find(wx, wy, searchRadius) ?? null;
}

export function resolveDoubleClickAction(node: LayoutNode | null, focusRootId: string): DoubleClickAction {
  if (!node) {
    return { kind: "zoomIn" };
  }
  if (node.depth === 0) {
    return focusRootId !== "root" ? { kind: "stepUp" } : { kind: "noop" };
  }
  if (node.directChildCount > 0 || node.hiddenChildren > 0) {
    return { kind: "drillDown", nodeId: node.id };
  }
  return { kind: "zoomToNode", nodeId: node.id };
}
