import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { CompassExploreResponse, CompassSearchResponse, Connection, Goal } from "../api/client";
import { Compass } from "./Compass";

const CONN: Connection = {
  bridge: "http://127.0.0.1:8788",
  credential: "tok",
  connectionId: "c1",
  name: "Test",
  permissions: ["read", "check_in", "manage"],
};

const READ_ONLY_CONN: Connection = {
  ...CONN,
  permissions: ["read"],
};

function makeExplore(over: Partial<CompassExploreResponse> = {}): CompassExploreResponse {
  return {
    tree_id: "omni-soul-tree",
    content_hash: "abc",
    backend: "onnx",
    index_mode: "exact",
    source_nodes: ["mental/mathematics/calculus/single-variable-calculus"],
    goal_nodes: [],
    ignored_node_ids: [],
    progression: [
      {
        node_id: "mental/mathematics/calculus/multivariable-and-vector-calculus",
        name: "Multivariable Calculus",
        category: "mental",
        path: ["Mental", "Mathematics", "Calculus", "Multivariable Calculus"],
        score: 0.91,
        reason: "Unlocked by Single-Variable Calculus (1/1 prerequisites met)",
        relation: "unlocks",
        via: ["mental/mathematics/calculus/single-variable-calculus"],
      },
    ],
    subspace_siblings: [
      {
        node_id: "mental/mathematics/linear-algebra",
        name: "Linear Algebra",
        category: "mental",
        path: ["Mental", "Mathematics", "Linear Algebra"],
        score: 0.72,
        reason: "Sibling under Mathematics",
        relation: "sibling",
        via: ["mental/mathematics/calculus/single-variable-calculus"],
      },
    ],
    cross_domain_sparks: [
      {
        node_id: "mental/computer-science/logic-gates",
        name: "Logic Gates",
        category: "mental",
        path: ["Mental", "Computer Science", "Logic Gates"],
        score: 0.64,
        reason: "Cross-domain spark across branches",
        relation: "cross_domain_spark",
        via: ["mental/mathematics/calculus/single-variable-calculus"],
      },
    ],
    goal_bridges: [],
    ...over,
  };
}

describe("Compass", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it("renders zero-goal mode with all 3 discovery lanes and plain reasons", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        const path = new URL(url).pathname;
        if (path === "/api/compass/explore") {
          return new Response(JSON.stringify(makeExplore()), { status: 200 });
        }
        if (path === "/api/goals") {
          return new Response(JSON.stringify({ goals: [] }), { status: 200 });
        }
        throw new Error(`Unexpected fetch ${path}`);
      }),
    );

    render(<Compass conn={CONN} canManage={true} skillTree={null} onFlash={vi.fn()} />);

    expect(await screen.findByText("Multivariable Calculus")).toBeInTheDocument();
    expect(screen.getByText("Linear Algebra")).toBeInTheDocument();
    expect(screen.getByText("Logic Gates")).toBeInTheDocument();
    expect(screen.getByText(/No goals set yet/i)).toBeInTheDocument();
    expect(screen.queryByText("Toward Your Goals")).not.toBeInTheDocument();
  });

  it("shows additive Toward Your Goals bridges without hiding non-goal sparks", async () => {
    const goal: Goal = {
      id: 1,
      owner_id: 1,
      title: "Build a GPT from scratch",
      description: "First-principles ML",
      status: "active",
      priority: "primary",
      anchors: [
        {
          goal_id: 1,
          tree_id: "omni-soul-tree",
          node_id: "mental/computer-science/machine-learning",
          role: "target",
          source: "search",
        },
      ],
    };

    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        const path = new URL(url).pathname;
        if (path === "/api/compass/explore") {
          return new Response(
            JSON.stringify(
              makeExplore({
                goal_nodes: ["mental/computer-science/machine-learning"],
                goal_bridges: [
                  {
                    node_id: "mental/computer-science/machine-learning",
                    name: "Machine Learning",
                    category: "mental",
                    path: ["Mental", "Computer Science", "Machine Learning"],
                    score: 0.88,
                    reason: "Stepping stone on 2-hop dependency path",
                    relation: "dependency_bridge",
                    via: ["mental/mathematics/calculus/single-variable-calculus"],
                    hops: 2,
                  },
                ],
              }),
            ),
            { status: 200 },
          );
        }
        if (path === "/api/goals") {
          return new Response(JSON.stringify({ goals: [goal] }), { status: 200 });
        }
        throw new Error(`Unexpected fetch ${path}`);
      }),
    );

    render(<Compass conn={CONN} canManage={true} skillTree={null} onFlash={vi.fn()} />);

    expect(await screen.findByText("Toward Your Goals")).toBeInTheDocument();
    expect(screen.getByText("Machine Learning")).toBeInTheDocument();
    // Non-goal cross-domain sparks remain visible
    expect(screen.getByText("Logic Gates")).toBeInTheDocument();
  });

  it("uses local MiniLM node-picker to create a goal and never auto-creates Dharma tasks", async () => {
    const calls: Array<{ method: string; path: string; body: unknown }> = [];
    const searchResp: CompassSearchResponse = {
      tree_id: "omni-soul-tree",
      content_hash: "abc",
      backend: "onnx",
      index_mode: "exact",
      query: "neural networks",
      results: [
        {
          node_id: "mental/computer-science/machine-learning",
          name: "Machine Learning",
          category: "mental",
          path: ["Mental", "Computer Science", "Machine Learning"],
          score: 0.79,
          reason: "Semantic match for 'neural networks'",
          relation: "search_match",
          via: [],
        },
      ],
    };

    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        const path = new URL(url).pathname;
        const method = init?.method ?? "GET";
        calls.push({ method, path, body: init?.body ? JSON.parse(String(init.body)) : null });
        if (path === "/api/compass/explore") {
          return new Response(JSON.stringify(makeExplore()), { status: 200 });
        }
        if (path === "/api/goals" && method === "GET") {
          return new Response(JSON.stringify({ goals: [] }), { status: 200 });
        }
        if (path === "/api/compass/search") {
          return new Response(JSON.stringify(searchResp), { status: 200 });
        }
        if (path === "/api/goals" && method === "POST") {
          return new Response(
            JSON.stringify({
              id: 7,
              owner_id: 1,
              title: "Understand transformers",
              description: "",
              status: "active",
              priority: "exploring",
              anchors: [],
            }),
            { status: 201 },
          );
        }
        throw new Error(`Unexpected ${method} ${path}`);
      }),
    );

    render(<Compass conn={CONN} canManage={true} skillTree={null} onFlash={vi.fn()} />);
    await screen.findByText("Multivariable Calculus");

    fireEvent.click(screen.getByRole("button", { name: /New goal/i }));
    fireEvent.change(screen.getByLabelText("Goal title"), {
      target: { value: "Understand transformers" },
    });
    fireEvent.change(screen.getByLabelText("Search nodes for goal"), {
      target: { value: "neural networks" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Find nodes" }));

    const pickBtn = await screen.findByRole("button", { name: "+ Machine Learning" });
    fireEvent.click(pickBtn);
    fireEvent.click(screen.getByRole("button", { name: "Save goal" }));

    await waitFor(() => {
      const post = calls.find((c) => c.path === "/api/goals" && c.method === "POST");
      expect(post).toBeDefined();
      expect(post?.body).toMatchObject({
        title: "Understand transformers",
        anchors: [
          {
            node_id: "mental/computer-science/machine-learning",
            role: "target",
            source: "search",
          },
        ],
      });
    });

    // Strictly never auto-creates Dharma tasks
    expect(calls.some((c) => c.path === "/api/tasks")).toBe(false);
  });

  it("pivots exploration when Explore is clicked and hides goal mutations in read-only mode", async () => {
    const exploreBodies: unknown[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        const path = new URL(url).pathname;
        if (path === "/api/compass/explore") {
          exploreBodies.push(init?.body ? JSON.parse(String(init.body)) : {});
          return new Response(JSON.stringify(makeExplore()), { status: 200 });
        }
        if (path === "/api/goals") {
          return new Response(JSON.stringify({ goals: [] }), { status: 200 });
        }
        throw new Error(`Unexpected fetch ${path}`);
      }),
    );

    render(<Compass conn={READ_ONLY_CONN} canManage={false} skillTree={null} onFlash={vi.fn()} />);
    await screen.findByText("Linear Algebra");

    expect(screen.queryByRole("button", { name: /New goal/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Pin/i })).not.toBeInTheDocument();

    const exploreButtons = screen.getAllByRole("button", { name: "Explore" });
    const firstExplore = exploreButtons[0];
    if (!firstExplore) throw new Error("Expected at least one Explore button");
    fireEvent.click(firstExplore);

    await waitFor(() => {
      expect(exploreBodies).toContainEqual({
        node_ids: ["mental/mathematics/calculus/multivariable-and-vector-calculus"],
      });
    });
  });

  it("scopes goal highlights and anchor navigation strictly to the active tree", async () => {
    const exploreBodies: unknown[] = [];
    const goal: Goal = {
      id: 11,
      owner_id: 1,
      title: "Cross-tree goal",
      description: "",
      status: "active",
      priority: "primary",
      anchors: [
        {
          goal_id: 11,
          tree_id: "other-tree",
          node_id: "mental/mathematics/linear-algebra",
          role: "target",
          source: "manual",
        },
        {
          goal_id: 11,
          tree_id: "omni-soul-tree",
          node_id: "mental/computer-science/logic-gates",
          role: "target",
          source: "manual",
        },
      ],
    };

    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        const path = new URL(url).pathname;
        if (path === "/api/compass/explore") {
          exploreBodies.push(init?.body ? JSON.parse(String(init.body)) : {});
          return new Response(JSON.stringify(makeExplore()), { status: 200 });
        }
        if (path === "/api/goals") {
          return new Response(JSON.stringify({ goals: [goal] }), { status: 200 });
        }
        throw new Error(`Unexpected fetch ${path}`);
      }),
    );

    render(<Compass conn={CONN} canManage={true} skillTree={null} onFlash={vi.fn()} />);
    await screen.findByText("Linear Algebra");

    // Only the active-tree node gets the Goal focus badge; shared node_id on other-tree does not.
    const focusBadges = screen.getAllByText("Goal focus");
    expect(focusBadges).toHaveLength(1);

    // Inactive tree anchor is clearly labeled and NOT a clickable button.
    const inactiveChip = screen.getByText("mental/mathematics/linear-algebra · other-tree (other tree)");
    expect(inactiveChip.tagName).toBe("SPAN");
    fireEvent.click(inactiveChip);
    expect(exploreBodies).toHaveLength(1);

    // Active tree anchor IS clickable and navigates.
    const activeChip = screen.getByRole("button", { name: "mental/computer-science/logic-gates" });
    fireEvent.click(activeChip);
    await waitFor(() => {
      expect(exploreBodies).toContainEqual({
        node_ids: ["mental/computer-science/logic-gates"],
      });
    });
  });

  it("preserves search result tree_id when active tree switches before saving goal", async () => {
    const calls: Array<{ method: string; path: string; body: unknown }> = [];
    let exploreCount = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        const path = new URL(url).pathname;
        const method = init?.method ?? "GET";
        calls.push({ method, path, body: init?.body ? JSON.parse(String(init.body)) : null });
        if (path === "/api/compass/explore") {
          exploreCount += 1;
          const treeId = exploreCount === 1 ? "tree-a" : "tree-b";
          return new Response(JSON.stringify(makeExplore({ tree_id: treeId })), { status: 200 });
        }
        if (path === "/api/goals" && method === "GET") {
          return new Response(JSON.stringify({ goals: [] }), { status: 200 });
        }
        if (path === "/api/compass/search") {
          const searchResp: CompassSearchResponse = {
            tree_id: "tree-a",
            content_hash: "abc",
            backend: "onnx",
            index_mode: "exact",
            query: "ml",
            results: [
              {
                node_id: "mental/computer-science/machine-learning",
                name: "Machine Learning",
                category: "mental",
                path: ["Mental", "Computer Science", "Machine Learning"],
                score: 0.81,
                reason: "Semantic match",
                relation: "search_match",
                via: [],
              },
            ],
          };
          return new Response(JSON.stringify(searchResp), { status: 200 });
        }
        if (path === "/api/goals" && method === "POST") {
          return new Response(
            JSON.stringify({
              id: 9,
              owner_id: 1,
              title: "Learn ML",
              description: "",
              status: "active",
              priority: "exploring",
              anchors: [],
            }),
            { status: 201 },
          );
        }
        throw new Error(`Unexpected ${method} ${path}`);
      }),
    );

    render(<Compass conn={CONN} canManage={true} skillTree={null} onFlash={vi.fn()} />);
    await screen.findByText("Multivariable Calculus");

    // Pick a node while active tree is tree-a
    fireEvent.click(screen.getByRole("button", { name: /New goal/i }));
    fireEvent.change(screen.getByLabelText("Goal title"), { target: { value: "Learn ML" } });
    fireEvent.change(screen.getByLabelText("Search nodes for goal"), { target: { value: "ml" } });
    fireEvent.click(screen.getByRole("button", { name: "Find nodes" }));
    fireEvent.click(await screen.findByRole("button", { name: "+ Machine Learning" }));

    // Switch active tree to tree-b before saving
    const exploreBtns = screen.getAllByRole("button", { name: "Explore" });
    const firstBtn = exploreBtns[0];
    if (!firstBtn) throw new Error("Expected Explore button");
    fireEvent.click(firstBtn);
    await screen.findByText(/Machine Learning · tree-a/);

    fireEvent.click(screen.getByRole("button", { name: "Save goal" }));

    await waitFor(() => {
      const post = calls.find((c) => c.path === "/api/goals" && c.method === "POST");
      expect(post).toBeDefined();
      expect(post?.body).toMatchObject({
        title: "Learn ML",
        anchors: [
          {
            node_id: "mental/computer-science/machine-learning",
            tree_id: "tree-a",
            role: "target",
            source: "search",
          },
        ],
      });
    });
  });

  it("shows the actual lexical_fallback backend in both search pickers when no model is loaded", async () => {
    const searchResp: CompassSearchResponse = {
      tree_id: "omni-soul-tree",
      content_hash: "abc",
      backend: "lexical_fallback",
      index_mode: "exact",
      query: "logic",
      results: [
        {
          node_id: "mental/computer-science/logic-gates",
          name: "Logic Gates",
          category: "mental",
          path: ["Mental", "Computer Science", "Logic Gates"],
          score: 0.55,
          reason: "Semantic match for 'logic'",
          relation: "search_match",
          via: [],
        },
      ],
    };

    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        const path = new URL(url).pathname;
        if (path === "/api/compass/explore") {
          return new Response(JSON.stringify(makeExplore({ backend: "lexical_fallback" })), {
            status: 200,
          });
        }
        if (path === "/api/goals") {
          return new Response(JSON.stringify({ goals: [] }), { status: 200 });
        }
        if (path === "/api/compass/search") {
          return new Response(JSON.stringify(searchResp), { status: 200 });
        }
        throw new Error(`Unexpected fetch ${path}`);
      }),
    );

    render(<Compass conn={CONN} canManage={true} skillTree={null} onFlash={vi.fn()} />);
    await screen.findByText("Multivariable Calculus");

    expect(screen.queryByText(/MiniLM/i)).not.toBeInTheDocument();
    const inspectInput = screen.getByLabelText("Inspect any node") as HTMLInputElement;
    expect(inspectInput.placeholder).not.toMatch(/MiniLM/i);
    expect(screen.getByText("Lexical fallback (no local model)")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /New goal/i }));
    fireEvent.change(screen.getByLabelText("Search nodes for goal"), { target: { value: "logic" } });
    fireEvent.click(screen.getByRole("button", { name: "Find nodes" }));

    await screen.findByRole("button", { name: "+ Logic Gates" });
    expect(screen.getAllByText("Lexical fallback (no local model)")).toHaveLength(2);
    expect(screen.queryByText(/MiniLM/i)).not.toBeInTheDocument();
  });

  it("shows ONNX MiniLM when the onnx backend is active", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        const path = new URL(url).pathname;
        if (path === "/api/compass/explore") {
          return new Response(JSON.stringify(makeExplore({ backend: "onnx" })), { status: 200 });
        }
        if (path === "/api/goals") {
          return new Response(JSON.stringify({ goals: [] }), { status: 200 });
        }
        throw new Error(`Unexpected fetch ${path}`);
      }),
    );

    render(<Compass conn={CONN} canManage={true} skillTree={null} onFlash={vi.fn()} />);
    await screen.findByText("Multivariable Calculus");
    expect(screen.getByText("ONNX MiniLM")).toBeInTheDocument();
  });
});
