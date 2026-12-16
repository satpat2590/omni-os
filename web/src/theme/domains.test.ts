import { describe, expect, it } from "vitest";
import type { SkillTree, SkillTreeNode } from "../api/client";
import { computeAtmaAura, domainPalette, recencyTier } from "./domains";

function node(category: string, name: string, points: number): SkillTreeNode {
  return {
    tag_id: null,
    name,
    category,
    points,
    verified_points: points,
    self_verified_points: 0,
    unverified_points: 0,
    completed_tasks: points > 0 ? 1 : 0,
    verified_completions: points > 0 ? 1 : 0,
    active_tasks: 1,
    last_completed_at: null,
    children: [],
  };
}

function treeWith(children: SkillTreeNode[]): SkillTree {
  const points = children.reduce((sum, c) => sum + c.points, 0);
  return {
    name: "All Skills",
    credit: "all",
    points,
    verified_points: points,
    self_verified_points: 0,
    unverified_points: 0,
    completed_tasks: children.reduce((sum, c) => sum + c.completed_tasks, 0),
    verified_completions: children.reduce((sum, c) => sum + c.verified_completions, 0),
    active_tasks: children.length,
    last_completed_at: null,
    children,
  };
}

describe("domainPalette", () => {
  it("returns dedicated botanical hues for the four core L1 domains", () => {
    expect(domainPalette("physical")).toMatchObject({
      key: "physical",
      label: "Physical",
      auraWord: "Emerald",
      base: "#34d399",
    });
    expect(domainPalette("MENTAL")).toMatchObject({
      key: "mental",
      label: "Mental",
      auraWord: "Sapphire",
      base: "#38bdf8",
    });
    expect(domainPalette("social")).toMatchObject({
      key: "social",
      label: "Social",
      auraWord: "Amber",
      base: "#fb923c",
    });
    expect(domainPalette("financial")).toMatchObject({
      key: "financial",
      label: "Financial",
      auraWord: "Gold",
      base: "#facc15",
    });
  });

  it("maps empty/null/unclassified categories to Silver Mist", () => {
    expect(domainPalette(null).key).toBe("unclassified");
    expect(domainPalette(undefined).base).toBe("#94a3b8");
    expect(domainPalette("  ").auraWord).toBe("Silver");
  });

  it("assigns deterministic luminous hues to custom overflow domains", () => {
    const a = domainPalette("creative");
    const b = domainPalette("Creative");
    expect(a).toEqual(b);
    expect(a.key).toBe("creative");
    expect(a.label).toBe("Creative");
    expect(["#c084fc", "#fb7185", "#2dd4bf", "#818cf8"]).toContain(a.base);
  });
});

describe("computeAtmaAura", () => {
  it("returns a Dormant Seed aura when the tree is null or has 0 points", () => {
    expect(computeAtmaAura(null)).toMatchObject({
      dormant: true,
      label: "Dormant Seed",
      totalPoints: 0,
      shares: [],
    });

    expect(computeAtmaAura(treeWith([node("physical", "Physical", 0)]))).toMatchObject({
      dormant: true,
      label: "Dormant Seed",
      totalPoints: 0,
    });
  });

  it("produces a single-domain aura when one domain dominates", () => {
    const aura = computeAtmaAura(treeWith([node("physical", "Physical", 90), node("mental", "Mental", 10)]));
    expect(aura.dormant).toBe(false);
    expect(aura.label).toBe("Emerald Aura");
    expect(aura.primaryColor).toBe("#34d399");
    expect(aura.secondaryColor).toBe("#38bdf8");
    expect(aura.totalPoints).toBe(100);
    expect(aura.shares[0]?.share).toBeCloseTo(0.9);
  });

  it("produces a dual-domain iridescent aura when two domains are significant", () => {
    const aura = computeAtmaAura(treeWith([node("mental", "Mental", 60), node("physical", "Physical", 40)]));
    expect(aura.dormant).toBe(false);
    expect(aura.label).toBe("Sapphire & Emerald Aura");
    expect(aura.gradientCss).toContain("#38bdf8");
    expect(aura.gradientCss).toContain("#34d399");
    expect(aura.orbCss).toContain("radial-gradient");
  });

  it("produces a Radiant Prism Aura without muddy RGB averaging when 3+ domains each exceed 18%", () => {
    const aura = computeAtmaAura(
      treeWith([
        node("physical", "Physical", 30),
        node("mental", "Mental", 28),
        node("social", "Social", 24),
        node("financial", "Financial", 18),
      ]),
    );
    expect(aura.dormant).toBe(false);
    expect(aura.label).toBe("Radiant Prism Aura");
    // Preserves crisp pure domain hex stops in multi-stop gradient rather than averaging into brown
    expect(aura.gradientCss).toContain("#34d399");
    expect(aura.gradientCss).toContain("#38bdf8");
    expect(aura.gradientCss).toContain("#fb923c");
    expect(aura.shares).toHaveLength(4);
  });
});

describe("recencyTier", () => {
  const now = Date.parse("2026-12-16T12:00:00Z");

  it("classifies hot (<=7d), warm (<=30d), calm (>30d), and none", () => {
    expect(recencyTier("2026-12-14T12:00:00Z", now)).toBe("hot");
    expect(recencyTier("2026-12-01T12:00:00Z", now)).toBe("warm");
    expect(recencyTier("2026-10-01T12:00:00Z", now)).toBe("calm");
    expect(recencyTier(null, now)).toBe("none");
    expect(recencyTier("not-a-date", now)).toBe("none");
  });
});
