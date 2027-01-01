import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Connection, SkillTree, SkillTreeNodeDetail } from "../api/client";
import { SoulTree } from "./SoulTree";

const conn: Connection = {
  bridge: "https://bridge.local",
  credential: "secret-token",
  connectionId: "conn-1",
  name: "web",
  permissions: ["read", "manage", "check_in", "confirm"],
};

const sampleTree: SkillTree = {
  name: "Atma Heart",
  credit: "all",
  points: 100,
  verified_points: 60,
  self_verified_points: 20,
  unverified_points: 20,
  completed_tasks: 6,
  verified_completions: 4,
  active_tasks: 2,
  last_completed_at: "2026-12-15T12:00:00Z",
  children: [
    {
      tag_id: null,
      name: "Physical",
      category: "physical",
      points: 60,
      verified_points: 40,
      self_verified_points: 10,
      unverified_points: 10,
      completed_tasks: 4,
      verified_completions: 3,
      active_tasks: 1,
      last_completed_at: "2026-12-15T12:00:00Z",
      children: [
        {
          tag_id: 10,
          name: "Strength Training",
          category: "physical",
          path: "Physical / Strength Training",
          points: 60,
          verified_points: 40,
          self_verified_points: 10,
          unverified_points: 10,
          completed_tasks: 4,
          verified_completions: 3,
          active_tasks: 1,
          last_completed_at: "2026-12-15T12:00:00Z",
          children: [
            {
              tag_id: 11,
              name: "Barbell Squats",
              category: "physical",
              path: "Physical / Strength Training / Barbell Squats",
              points: 60,
              verified_points: 40,
              self_verified_points: 10,
              unverified_points: 10,
              completed_tasks: 4,
              verified_completions: 3,
              active_tasks: 1,
              last_completed_at: "2026-12-15T12:00:00Z",
              children: [],
            },
          ],
        },
      ],
    },
    {
      tag_id: null,
      name: "Mental",
      category: "mental",
      points: 40,
      verified_points: 20,
      self_verified_points: 10,
      unverified_points: 10,
      completed_tasks: 2,
      verified_completions: 1,
      active_tasks: 1,
      last_completed_at: "2026-12-14T12:00:00Z",
      children: [
        {
          tag_id: 20,
          name: "Deep Reading",
          category: "mental",
          path: "Mental / Deep Reading",
          points: 40,
          verified_points: 20,
          self_verified_points: 10,
          unverified_points: 10,
          completed_tasks: 2,
          verified_completions: 1,
          active_tasks: 1,
          last_completed_at: "2026-12-14T12:00:00Z",
          children: [],
        },
      ],
    },
  ],
};

const strengthDetail: SkillTreeNodeDetail = {
  kind: "tag",
  tag_id: 10,
  name: "Strength Training",
  category: "physical",
  path: "Physical / Strength Training",
  credit: "all",
  points: 60,
  verified_points: 40,
  self_verified_points: 10,
  unverified_points: 10,
  completed_tasks: 4,
  verified_completions: 3,
  last_completed_at: "2026-12-15T12:00:00Z",
  active_tasks: [
    {
      id: 77,
      title: "Morning Kettlebell Session",
      kind: "routine",
      is_active: true,
      due_date: null,
      progress: {
        start: "2026-12-14",
        end: "2026-12-20",
        target: 3,
        done: 1,
        can_check_in: true,
      },
      soul_tree_paths: [{ tag_id: 10, category: "physical", path: ["Physical", "Strength Training"] }],
    },
  ],
  recent_completions: [
    {
      id: 501,
      task_id: 77,
      task_title: "Morning Kettlebell Session",
      points: 20,
      credit_state: "verified",
      verdict: "accepted",
      completed_at: "2026-12-15T12:00:00Z",
      notes: "Felt strong through 5 sets",
      source: "mcp",
      connection_name: "guide-bot",
    },
  ],
};

beforeEach(() => {
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null);
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("SoulTree screen", () => {
  it("renders Atma Aura HUD, domain points, credit filter toggle, and visual legend", async () => {
    const onCreditChange = vi.fn();
    render(
      <SoulTree
        conn={conn}
        skillTree={sampleTree}
        credit="all"
        onCreditChange={onCreditChange}
        theme="dark"
        canCheckIn
        canManage
        onCompleteTask={vi.fn()}
        onAddTask={vi.fn()}
      />,
    );

    expect(screen.getByText("Emerald & Sapphire Aura")).toBeInTheDocument();
    expect(screen.getByText("100 pts")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Verified" }));
    expect(onCreditChange).toHaveBeenCalledWith("verified");

    await userEvent.click(screen.getByRole("button", { name: "Toggle Soul Tree legend" }));
    expect(screen.getByText("Reading Your Canopy")).toBeInTheDocument();
    expect(screen.getByText(/Foliage cloud/)).toBeInTheDocument();
  });

  it("switches to Canopy List, opens NodeInspector on click, loads node detail, and allows completing an active task", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify(strengthDetail)));
    vi.stubGlobal("fetch", fetchMock);
    const onCompleteTask = vi.fn();

    render(
      <SoulTree
        conn={conn}
        skillTree={sampleTree}
        credit="all"
        onCreditChange={vi.fn()}
        theme="dark"
        canCheckIn
        canManage
        onCompleteTask={onCompleteTask}
        onAddTask={vi.fn()}
      />,
    );

    await userEvent.click(screen.getByRole("button", { name: "List" }));
    expect(screen.getByRole("list", { name: "Soul Tree canopy list" })).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: /^Strength Training/ }));

    await waitFor(() => {
      expect(screen.getByRole("complementary", { name: "Inspect Strength Training" })).toBeInTheDocument();
      expect(screen.getAllByText("Morning Kettlebell Session").length).toBeGreaterThanOrEqual(1);
    });

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url] = fetchMock.mock.calls[0] as unknown as [string];
    expect(url).toBe("https://bridge.local/api/skill-tree/nodes/10?credit=all&limit=30");
    expect(screen.getByText("via guide-bot")).toBeInTheDocument();
    expect(screen.getByText("Felt strong through 5 sets")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Complete" }));
    expect(onCompleteTask).toHaveBeenCalledWith(
      expect.objectContaining({ id: 77, title: "Morning Kettlebell Session" }),
    );
  });

  it("shows a two-home node in both places, as one node with a split", async () => {
    const yogaCredit = { verified_points: 15, self_verified_points: 0, unverified_points: 0 };
    const counts = { completed_tasks: 3, verified_completions: 3, active_tasks: 1, last_completed_at: null };
    const branch = (name: string, children: SkillTree["children"]) => ({
      ...yogaCredit,
      ...counts,
      tag_id: null,
      name,
      category: name.toLowerCase(),
      points: 15,
      children,
    });
    const home = {
      tag_id: 86,
      category: "mental",
      path: ["Mindfulness and Focus"],
      points: 15,
      ...yogaCredit,
    };
    const tree: SkillTree = {
      ...sampleTree,
      points: 30,
      children: [
        branch("Physical", [
          {
            ...yogaCredit,
            ...counts,
            tag_id: 12,
            name: "Yoga",
            category: "physical",
            path: "Yoga",
            points: 15,
            second_home: home,
            children: [],
          },
        ]),
        branch("Mental", [
          {
            ...yogaCredit,
            ...counts,
            tag_id: 86,
            name: "Mindfulness and Focus",
            category: "mental",
            path: "Mindfulness and Focus",
            points: 15,
            linked: [
              {
                tag_id: 12,
                name: "Yoga",
                category: "physical",
                path: "Yoga",
                points: 15,
                ...yogaCredit,
                completed_tasks: 3,
                active_tasks: 1,
                last_completed_at: null,
              },
            ],
            children: [],
          },
        ]),
      ],
    };
    const detail = (linked: boolean): SkillTreeNodeDetail => ({
      ...strengthDetail,
      tag_id: 12,
      name: "Yoga",
      path: "Yoga",
      points: linked ? 15 : 30,
      verified_points: linked ? 15 : 30,
      self_verified_points: 0,
      unverified_points: 0,
      second_home: linked ? home : { ...home, points: 0, verified_points: 0 },
      active_tasks: [
        {
          id: 5,
          title: "Evening yoga",
          kind: "task",
          is_active: true,
          due_date: null,
          progress: null,
          soul_tree_paths: [
            {
              tag_id: 12,
              category: "physical",
              path: ["Yoga"],
              second_home: { category: "mental", path: ["Mindfulness and Focus"], linked },
            },
          ],
        },
      ],
      recent_completions: [],
    });
    let linked = true;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (_url: string, init?: RequestInit) => {
        if (init?.method === "POST") linked = false;
        return new Response(JSON.stringify(init?.method === "POST" ? { id: 5 } : detail(linked)));
      }),
    );
    const onTaskChanged = vi.fn();
    render(
      <SoulTree
        conn={conn}
        skillTree={tree}
        credit="all"
        onCreditChange={vi.fn()}
        theme="dark"
        canCheckIn
        canManage
        onCompleteTask={vi.fn()}
        onTaskChanged={onTaskChanged}
        onAddTask={vi.fn()}
      />,
    );
    await userEvent.click(screen.getByRole("button", { name: "List" }));
    const list = screen.getByRole("list", { name: "Soul Tree canopy list" });
    const expand = within(list).queryByRole("button", { name: /Expand Mindfulness and Focus/ });
    if (expand) await userEvent.click(expand);
    const entry = within(list).getByText("linked from Physical");
    await userEvent.click(entry);

    const page = await screen.findByRole("complementary", { name: "Inspect Yoga" });
    const split = within(page).getByRole("region", { name: "Where its points go" });
    expect(split).toHaveTextContent("Builds Physical and Mental. Points are split equally.");
    expect(split).toHaveTextContent("Physical 15");
    expect(split).toHaveTextContent("Mental 15");

    await userEvent.click(
      await within(page).findByRole("checkbox", { name: "Count Evening yoga as Mental too" }),
    );
    await waitFor(() => expect(split).toHaveTextContent("Mental 0"));
    expect(split).toHaveTextContent("Physical 30");
    expect(onTaskChanged).toHaveBeenCalledTimes(1);

    await userEvent.click(within(page).getByRole("button", { name: "Mental › Mindfulness and Focus" }));
    const other = await screen.findByRole("complementary", { name: "Inspect Mindfulness and Focus" });
    expect(within(other).getByRole("region", { name: "Linked from other categories" })).toHaveTextContent(
      "from Physical",
    );
  });

  it("shows a serene dormant seed invitation with Add your first task CTA when empty", async () => {
    const onAddTask = vi.fn();
    const emptyTree: SkillTree = {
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
      children: [
        {
          tag_id: null,
          name: "Physical",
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
        },
      ],
    };

    render(
      <SoulTree
        conn={conn}
        skillTree={emptyTree}
        credit="all"
        onCreditChange={vi.fn()}
        theme="light"
        canCheckIn
        canManage
        onCompleteTask={vi.fn()}
        onAddTask={onAddTask}
      />,
    );

    expect(screen.getByText("Dormant Seed")).toBeInTheDocument();
    expect(screen.getByText("Your Soul Tree awaits its first spark")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Add your first task" }));
    expect(onAddTask).toHaveBeenCalledTimes(1);
  });

  it("jumps to a matching leaf via instant search and opens NodeInspector", async () => {
    const fetchMock = vi.fn(
      async () =>
        new Response(
          JSON.stringify({
            ...strengthDetail,
            tag_id: 11,
            name: "Barbell Squats",
            path: "Physical / Strength Training / Barbell Squats",
          }),
        ),
    );
    vi.stubGlobal("fetch", fetchMock);

    render(
      <SoulTree
        conn={conn}
        skillTree={sampleTree}
        credit="all"
        onCreditChange={vi.fn()}
        theme="dark"
        canCheckIn
        canManage
        onCompleteTask={vi.fn()}
        onAddTask={vi.fn()}
      />,
    );

    const search = screen.getByRole("searchbox", { name: "Search Soul Tree nodes" });
    await userEvent.type(search, "Squats");

    const option = await screen.findByRole("option", { name: /Barbell Squats/ });
    await userEvent.click(option);

    await waitFor(() => {
      expect(screen.getByRole("complementary", { name: "Inspect Barbell Squats" })).toBeInTheDocument();
    });
    const [url] = fetchMock.mock.calls[0] as unknown as [string];
    expect(url).toBe("https://bridge.local/api/skill-tree/nodes/11?credit=all&limit=30");
  });

  it("drills into a domain via quick-jump chip, navigates breadcrumbs & sibling switcher, and explores sub-branches from NodeInspector", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify(strengthDetail)));
    vi.stubGlobal("fetch", fetchMock);

    render(
      <SoulTree
        conn={conn}
        skillTree={sampleTree}
        credit="all"
        onCreditChange={vi.fn()}
        theme="dark"
        canCheckIn
        canManage
        onCompleteTask={vi.fn()}
        onAddTask={vi.fn()}
      />,
    );

    // Quick-drill into Physical domain from the top scope bar.
    const scopeNav = screen.getByRole("navigation", { name: "Soul Tree scope navigation" });
    await userEvent.click(scopeNav.querySelector("button") as HTMLButtonElement);

    // Breadcrumb trail should now show "Canopy" -> "Physical" and a step-up button.
    expect(within(scopeNav).getByRole("button", { name: "Step up to parent branch" })).toBeInTheDocument();
    expect(within(scopeNav).getByRole("button", { name: "Canopy" })).toBeInTheDocument();

    // Open sibling switcher dropdown and jump laterally to Mental.
    await userEvent.click(within(scopeNav).getByRole("button", { name: /^Physical/ }));
    const siblingList = await screen.findByRole("listbox", { name: "Switch sibling branch" });
    expect(siblingList).toBeInTheDocument();
    await userEvent.click(screen.getByRole("option", { name: /Mental/ }));

    // Now scoped to Mental; step back up to global root.
    expect(within(scopeNav).getByRole("button", { name: /^Mental/ })).toBeInTheDocument();
    await userEvent.click(within(scopeNav).getByRole("button", { name: "Step up to parent branch" }));
    expect(
      within(scopeNav).queryByRole("button", { name: "Step up to parent branch" }),
    ).not.toBeInTheDocument();

    // Switch to List view, open Strength Training inspector, and drill into its subtree from NodeInspector.
    await userEvent.click(screen.getByRole("button", { name: "List" }));
    await userEvent.click(screen.getByRole("button", { name: /^Strength Training/ }));
    const inspector = await screen.findByRole("complementary", { name: "Inspect Strength Training" });
    expect(inspector).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /Explore subtree/ }));

    // Scope breadcrumb should now include Strength Training and both CanopyList and NodeInspector show Barbell Squats.
    const canopyList = screen.getByRole("list", { name: "Soul Tree canopy list" });
    expect(within(scopeNav).getByRole("button", { name: "Step up to parent branch" })).toBeInTheDocument();
    expect(within(canopyList).getByRole("button", { name: /^Barbell Squats/ })).toBeInTheDocument();
    expect(within(inspector).getByRole("button", { name: /^Barbell Squats/ })).toBeInTheDocument();
  });
});
