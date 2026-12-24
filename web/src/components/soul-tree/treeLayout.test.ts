import { describe, expect, it } from "vitest";
import type { SkillTree, SkillTreeNode } from "../../api/client";
import { buildSoulTreeIndex, getAncestryTrail, searchSoulTreeIndex } from "./treeIndex";
import { buildSoulTreeLayout, PROGRESSIVE_CANOPY_BUDGET } from "./treeLayout";

function makeNode(overrides: Partial<SkillTreeNode> & { name: string }): SkillTreeNode {
  return {
    tag_id: null,
    category: "physical",
    points: 0,
    verified_points: 0,
    self_verified_points: 0,
    unverified_points: 0,
    completed_tasks: 0,
    verified_completions: 0,
    active_tasks: 0,
    last_completed_at: null,
    children: [],
    ...overrides,
  };
}

function makeTree(children: SkillTreeNode[], overrides: Partial<SkillTree> = {}): SkillTree {
  return {
    name: "Atma Heart",
    credit: "all",
    points: 0,
    verified_points: 0,
    self_verified_points: 0,
    unverified_points: 0,
    completed_tasks: 0,
    verified_completions: 0,
    active_tasks: 0,
    last_completed_at: null,
    children,
    ...overrides,
  };
}

describe("buildSoulTreeLayout", () => {
  it("gracefully renders all L1 domain boughs and frontier buds for a dormant empty tree", () => {
    const dormantTree = makeTree([
      makeNode({
        name: "Physical",
        category: "physical",
        children: [
          makeNode({
            tag_id: 1,
            name: "Strength",
            category: "physical",
            children: [makeNode({ tag_id: 10, name: "Squats", category: "physical" })],
          }),
          makeNode({ tag_id: 2, name: "Cardio", category: "physical" }),
          makeNode({ tag_id: 3, name: "Mobility", category: "physical" }),
          makeNode({ tag_id: 4, name: "Sleep", category: "physical" }),
        ],
      }),
      makeNode({
        name: "Mental",
        category: "mental",
        children: [makeNode({ tag_id: 5, name: "Focus", category: "mental" })],
      }),
      makeNode({ name: "Social", category: "social" }),
      makeNode({ name: "Financial", category: "financial" }),
    ]);

    const layout = buildSoulTreeLayout(dormantTree, "living", Date.parse("2026-12-16T00:00:00Z"));
    expect(layout.byCategory.has("physical")).toBe(true);
    expect(layout.byCategory.has("mental")).toBe(true);
    expect(layout.byCategory.has("social")).toBe(true);
    expect(layout.byCategory.has("financial")).toBe(true);
    expect(layout.litNodeCount).toBe(0);
    // Up to 3 top-level dormant buds kept on Physical; 4th dormant bud + deep grandchildren pruned.
    expect(layout.byTagId.has(1)).toBe(true);
    expect(layout.byTagId.has(3)).toBe(true);
    expect(layout.byTagId.has(4)).toBe(false);
    expect(layout.byTagId.has(10)).toBe(false);
    // Upward organic growth: all non-root nodes sit above y = 0.
    for (const node of layout.nodes) {
      if (node.depth > 0) {
        expect(node.y).toBeLessThan(0);
      }
    }
  });

  it("prunes deep dormant subtrees in living mode while keeping lit nodes, ancestors, active tasks, and sibling buds", () => {
    const deepLitLeaf = makeNode({
      tag_id: 101,
      name: "Barbell Squats",
      category: "physical",
      points: 45,
      verified_points: 30,
      unverified_points: 15,
      completed_tasks: 3,
      verified_completions: 2,
      last_completed_at: "2026-12-15T10:00:00Z",
    });

    const activeTaskLeaf = makeNode({
      tag_id: 102,
      name: "Deadlifts",
      category: "physical",
      active_tasks: 2,
    });

    const tree = makeTree(
      [
        makeNode({
          name: "Physical",
          category: "physical",
          points: 45,
          verified_points: 30,
          active_tasks: 2,
          children: [
            makeNode({
              tag_id: 10,
              name: "Strength",
              category: "physical",
              points: 45,
              verified_points: 30,
              active_tasks: 2,
              children: [
                deepLitLeaf,
                activeTaskLeaf,
                makeNode({ tag_id: 103, name: "Bench Press", category: "physical" }),
                makeNode({ tag_id: 104, name: "Overhead Press", category: "physical" }),
                makeNode({
                  tag_id: 105,
                  name: "Olympic Lifts",
                  category: "physical",
                  children: [makeNode({ tag_id: 106, name: "Clean & Jerk", category: "physical" })],
                }),
              ],
            }),
            makeNode({
              tag_id: 20,
              name: "Cardio",
              category: "physical",
              children: [
                makeNode({
                  tag_id: 201,
                  name: "Marathon",
                  category: "physical",
                  children: [makeNode({ tag_id: 202, name: "Tempo Runs", category: "physical" })],
                }),
              ],
            }),
          ],
        }),
        makeNode({ name: "Mental", category: "mental" }),
      ],
      { points: 45, verified_points: 30, active_tasks: 2 },
    );

    const nowMs = Date.parse("2026-12-16T00:00:00Z");
    const living = buildSoulTreeLayout(tree, "living", nowMs);
    const full = buildSoulTreeLayout(tree, "full", nowMs);

    // Lit node + ancestors + active task node are kept in living mode.
    expect(living.byTagId.has(10)).toBe(true);
    expect(living.byTagId.has(101)).toBe(true);
    expect(living.byTagId.has(102)).toBe(true);
    // Immediate sibling buds (103, 104) kept, 3rd dormant sibling (105) + deep dormant child (106) pruned.
    expect(living.byTagId.has(103)).toBe(true);
    expect(living.byTagId.has(104)).toBe(true);
    expect(living.byTagId.has(105)).toBe(false);
    expect(living.byTagId.has(106)).toBe(false);
    // Deep dormant subtree under Cardio (201, 202) pruned while Cardio itself remains an L1 bud.
    expect(living.byTagId.has(20)).toBe(true);
    expect(living.byTagId.has(201)).toBe(false);
    expect(living.byTagId.has(202)).toBe(false);

    // Full mode keeps every node in the catalog.
    expect(full.nodes.length).toBe(full.totalCatalogNodes);
    expect(full.byTagId.has(106)).toBe(true);
    expect(full.byTagId.has(202)).toBe(true);

    // Check metadata on the lit verified leaf.
    const squat = living.byTagId.get(101);
    expect(squat).toBeDefined();
    expect(squat?.isLit).toBe(true);
    expect(squat?.hasVerified).toBe(true);
    expect(squat?.recency).toBe("hot");
    expect(squat?.ancestorIds).toEqual(["tag:10", "cat:physical", "root"]);
    expect(squat?.radius).toBeGreaterThan(8);
  });

  it("handles a 1,000-node 4-level SkillTree cleanly in under 100ms with finite geometry and valid edges", () => {
    const domains = ["physical", "mental", "social", "financial"];
    let nextTagId = 1;
    let totalPoints = 0;

    // 4 domains * 5 L2 * 7 L3 * 7 L4 = 980 L4 + 140 L3 + 20 L2 + 4 L1 + 1 root = 1,145 nodes!
    const l1Nodes: SkillTreeNode[] = domains.map((domain, dIdx) => {
      let domainPts = 0;
      const l2Nodes: SkillTreeNode[] = Array.from({ length: 5 }, (_, i) => {
        let l2Pts = 0;
        const l3Nodes: SkillTreeNode[] = Array.from({ length: 7 }, (_, j) => {
          let l3Pts = 0;
          const l4Nodes: SkillTreeNode[] = Array.from({ length: 7 }, (_, k) => {
            const id = nextTagId++;
            const pts = (id + dIdx) % 9 === 0 ? ((id * 7) % 60) + 5 : 0;
            l3Pts += pts;
            return makeNode({
              tag_id: id,
              name: `${domain}-leaf-${i}-${j}-${k}`,
              category: domain,
              points: pts,
              verified_points: pts > 20 ? Math.floor(pts / 2) : 0,
              unverified_points: pts > 20 ? Math.ceil(pts / 2) : pts,
              completed_tasks: pts > 0 ? 2 : 0,
            });
          });
          l2Pts += l3Pts;
          const id = nextTagId++;
          return makeNode({
            tag_id: id,
            name: `${domain}-branch-${i}-${j}`,
            category: domain,
            points: l3Pts,
            children: l4Nodes,
          });
        });
        domainPts += l2Pts;
        const id = nextTagId++;
        return makeNode({
          tag_id: id,
          name: `${domain}-field-${i}`,
          category: domain,
          points: l2Pts,
          children: l3Nodes,
        });
      });
      totalPoints += domainPts;
      return makeNode({
        name: domain.charAt(0).toUpperCase() + domain.slice(1),
        category: domain,
        points: domainPts,
        children: l2Nodes,
      });
    });

    const bigTree = makeTree(l1Nodes, { points: totalPoints });

    const start = performance.now();
    const layout = buildSoulTreeLayout(bigTree, "full", Date.parse("2026-12-16T00:00:00Z"));
    const elapsedMs = performance.now() - start;

    expect(layout.nodes.length).toBeGreaterThanOrEqual(1000);
    expect(layout.edges.length).toBe(layout.nodes.length - 1);
    expect(elapsedMs).toBeLessThan(100);
    expect(layout.bounds.width).toBeGreaterThan(200);
    expect(layout.bounds.height).toBeGreaterThan(200);
    expect(Number.isFinite(layout.bounds.minX)).toBe(true);
    expect(Number.isFinite(layout.bounds.maxY)).toBe(true);

    for (const node of layout.nodes) {
      expect(Number.isFinite(node.x)).toBe(true);
      expect(Number.isFinite(node.y)).toBe(true);
      expect(Number.isFinite(node.angle)).toBe(true);
      expect(node.radius).toBeGreaterThan(0);
    }

    for (const edge of layout.edges) {
      expect(Number.isFinite(edge.x1)).toBe(true);
      expect(Number.isFinite(edge.y1)).toBe(true);
      expect(Number.isFinite(edge.cx1)).toBe(true);
      expect(Number.isFinite(edge.cy1)).toBe(true);
      expect(Number.isFinite(edge.cx2)).toBe(true);
      expect(Number.isFinite(edge.cy2)).toBe(true);
      expect(Number.isFinite(edge.x2)).toBe(true);
      expect(Number.isFinite(edge.y2)).toBe(true);
      expect(edge.widthStart).toBeGreaterThanOrEqual(edge.widthEnd);
    }

    // Deterministic across runs.
    const layoutAgain = buildSoulTreeLayout(bigTree, "full", Date.parse("2026-12-16T00:00:00Z"));
    expect(layoutAgain.nodes[500]?.x).toBe(layout.nodes[500]?.x);
    expect(layoutAgain.nodes[500]?.y).toBe(layout.nodes[500]?.y);
  });

  it("scales cleanly to 10,000+ nodes with fast search, progressive cluster budgeting, and subtree drill-down", () => {
    const domains = ["physical", "mental", "social", "financial"];
    let nextTagId = 1;
    let totalPoints = 0;
    let targetMentalFieldId = 0;
    let targetDeepLeafId = 0;

    // 4 * 10 * 16 * 16 = 10,240 L4 + 640 L3 + 40 L2 + 4 L1 + 1 root = 10,925 nodes
    const l1Nodes: SkillTreeNode[] = domains.map((domain, dIdx) => {
      let domainPts = 0;
      const l2Nodes: SkillTreeNode[] = Array.from({ length: 10 }, (_, i) => {
        let l2Pts = 0;
        const l3Nodes: SkillTreeNode[] = Array.from({ length: 16 }, (_, j) => {
          let l3Pts = 0;
          const l4Nodes: SkillTreeNode[] = Array.from({ length: 16 }, (_, k) => {
            const id = nextTagId++;
            const pts = (id + dIdx) % 37 === 0 ? ((id * 11) % 80) + 5 : 0;
            l3Pts += pts;
            const isSpecial = domain === "mental" && i === 3 && j === 7 && k === 9;
            if (isSpecial) targetDeepLeafId = id;
            return makeNode({
              tag_id: id,
              name: isSpecial ? "Quantum Topology Mastery" : `${domain}-leaf-${i}-${j}-${k}`,
              category: domain,
              points: pts,
            });
          });
          l2Pts += l3Pts;
          const id = nextTagId++;
          return makeNode({
            tag_id: id,
            name: `${domain}-branch-${i}-${j}`,
            category: domain,
            points: l3Pts,
            children: l4Nodes,
          });
        });
        domainPts += l2Pts;
        const id = nextTagId++;
        if (domain === "mental" && i === 3) targetMentalFieldId = id;
        return makeNode({
          tag_id: id,
          name: `${domain}-field-${i}`,
          category: domain,
          points: l2Pts,
          children: l3Nodes,
        });
      });
      totalPoints += domainPts;
      return makeNode({
        name: domain.charAt(0).toUpperCase() + domain.slice(1),
        category: domain,
        points: domainPts,
        children: l2Nodes,
      });
    });

    const hugeTree = makeTree(l1Nodes, { points: totalPoints });
    const nowMs = Date.parse("2026-12-16T00:00:00Z");

    const indexStart = performance.now();
    const index = buildSoulTreeIndex(hugeTree, nowMs);
    const indexMs = performance.now() - indexStart;
    expect(index.totalCatalogNodes).toBe(10_925);
    expect(indexMs).toBeLessThan(250);

    // Sub-millisecond/low-millisecond multi-token search across 10,925 nodes.
    const searchStart = performance.now();
    const hits = searchSoulTreeIndex(index, "mental quantum topology", { limit: 8 });
    const searchMs = performance.now() - searchStart;
    expect(searchMs).toBeLessThan(30);
    expect(hits[0]?.tagId).toBe(targetDeepLeafId);
    expect(getAncestryTrail(index, `tag:${targetDeepLeafId}`).map((n) => n.id)).toContain(
      `tag:${targetMentalFieldId}`,
    );

    // Progressive canopy budgeting folds 10,925 nodes into ~420 legible nodes + cluster buds.
    const progStart = performance.now();
    const progressive = buildSoulTreeLayout(hugeTree, "full", nowMs, {
      index,
      maxVisibleNodes: PROGRESSIVE_CANOPY_BUDGET,
    });
    const progMs = performance.now() - progStart;
    expect(progMs).toBeLessThan(150);
    expect(progressive.nodes.length).toBeLessThanOrEqual(PROGRESSIVE_CANOPY_BUDGET);
    expect(progressive.collapsedNodeCount).toBeGreaterThan(10_000);
    expect(progressive.nodes.some((n) => n.isCluster && n.hiddenChildren > 0)).toBe(true);

    // Subtree drill-down re-roots an L2 branch (~273 nodes) at (0, 0) with full detail & finite coords.
    const drilled = buildSoulTreeLayout(hugeTree, "full", nowMs, {
      index,
      focusRootId: `tag:${targetMentalFieldId}`,
      maxVisibleNodes: PROGRESSIVE_CANOPY_BUDGET,
    });
    expect(drilled.focusRootId).toBe(`tag:${targetMentalFieldId}`);
    expect(drilled.focusNode.x).toBe(0);
    expect(drilled.focusNode.y).toBe(0);
    expect(drilled.focusNode.depth).toBe(0);
    expect(drilled.scopeCatalogNodes).toBe(1 + 16 + 16 * 16);
    expect(drilled.collapsedNodeCount).toBe(0);
    expect(drilled.byTagId.has(targetDeepLeafId)).toBe(true);
    expect(drilled.byTagId.get(targetDeepLeafId)?.ancestorIds).toContain("cat:mental");

    // Edge bounding boxes are precomputed and valid.
    for (const edge of drilled.edges) {
      expect(edge.minX).toBeLessThanOrEqual(edge.maxX);
      expect(edge.minY).toBeLessThanOrEqual(edge.maxY);
      expect(Number.isFinite(edge.minX)).toBe(true);
    }
  });
});
