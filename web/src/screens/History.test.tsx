import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import type { Completion, Connection } from "../api/client";
import { History } from "./History";

const conn: Connection = {
  bridge: "https://b.local",
  credential: "cred",
  connectionId: "c",
  name: "app",
  permissions: ["read", "confirm"],
};

const waiting: Completion = {
  id: 11,
  task_id: 3,
  task_title: "Run 5k",
  task_category: "physical",
  completed_at: "2026-12-02T09:00:00Z",
  points: 30,
  credit_state: "unverified",
  source: "rest",
  verdict: "needs_owner",
  rationale: "no evidence was offered",
};

afterEach(() => vi.unstubAllGlobals());

it("lets the owner confirm a check-in that waits for them", async () => {
  const fetchMock = vi.fn(
    async () =>
      new Response(JSON.stringify({ completion_id: 11, verdict: "accepted", credit_state: "self_verified" })),
  );
  vi.stubGlobal("fetch", fetchMock);
  const onConfirmed = vi.fn();
  render(<History conn={conn} completions={[waiting]} queued={[]} canConfirm onConfirmed={onConfirmed} />);
  expect(screen.getByText("Needs you")).toBeInTheDocument();
  expect(screen.getByText(/1 check-in awaiting your confirmation/i)).toBeInTheDocument();
  expect(screen.getByText(/no evidence was offered/)).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Confirm Run 5k" }));
  expect(onConfirmed).toHaveBeenCalledWith(
    expect.objectContaining({ id: 11, credit_state: "self_verified" }),
  );
  const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
  expect(url).toBe("https://b.local/api/completions/11/confirm");
  expect((init.headers as Record<string, string>)["Idempotency-Key"]).toMatch(/^app:/);
});

it("offers no confirm without the permission, and labels settled credit", () => {
  render(
    <History
      conn={conn}
      completions={[
        waiting,
        { ...waiting, id: 12, task_title: "Read", credit_state: "verified", verdict: "accepted" },
      ]}
      queued={[]}
      canConfirm={false}
      onConfirmed={() => {}}
    />,
  );
  expect(screen.queryByRole("button", { name: /Confirm/ })).toBeNull();
  expect(screen.getByText("Verified")).toBeInTheDocument();
});

it("shows external guide attribution, filters by search/domain/credit, and triggers Load more", async () => {
  const onLoadMore = vi.fn();
  const botCompletion: Completion = {
    id: 20,
    task_id: 8,
    task_title: "Morning Mobility",
    task_category: "physical",
    completed_at: "2026-12-03T08:00:00Z",
    points: 15,
    credit_state: "verified",
    source: "mcp",
    connection_name: "coach-bot",
    verdict: "accepted",
    notes: "Hip openers and shoulders",
  };
  const webCompletion: Completion = {
    id: 21,
    task_id: 9,
    task_title: "Read Algorithms",
    task_category: "mental",
    completed_at: "2026-12-03T10:00:00Z",
    points: 20,
    credit_state: "self_verified",
    source: "rest",
    connection_name: "web:owner",
    verdict: "accepted",
    notes: "Dynamic programming chapter",
  };

  render(
    <History
      conn={conn}
      completions={[botCompletion, webCompletion]}
      queued={[]}
      canConfirm={false}
      onConfirmed={() => {}}
      hasMore
      onLoadMore={onLoadMore}
    />,
  );

  // External guide badge appears for coach-bot, NOT for web:owner session
  expect(screen.getByText("via coach-bot")).toBeInTheDocument();
  expect(screen.queryByText(/via web:/)).toBeNull();
  // No Dokim attention banner when no needs_owner items exist
  expect(screen.queryByText(/awaiting your confirmation/i)).toBeNull();

  // Filter by search
  await userEvent.type(screen.getByLabelText("Search history"), "Dynamic");
  expect(screen.getByText("Read Algorithms")).toBeInTheDocument();
  expect(screen.queryByText("Morning Mobility")).toBeNull();

  await userEvent.clear(screen.getByLabelText("Search history"));
  // Filter by domain
  await userEvent.click(screen.getByRole("button", { name: "Physical" }));
  expect(screen.getByText("Morning Mobility")).toBeInTheDocument();
  expect(screen.queryByText("Read Algorithms")).toBeNull();

  // Load more
  await userEvent.click(screen.getByRole("button", { name: "Load more" }));
  expect(onLoadMore).toHaveBeenCalledTimes(1);
});

it.each([
  ["all", 20, "All"],
  ["trusted", 10, "Trusted"],
  ["verified", 10, "Verified"],
] as const)("separates the %s projection from the stored credit breakdown", (credit, points, label) => {
  render(
    <History
      conn={conn}
      completions={[waiting]}
      skillTree={{
        name: "All Skills",
        credit,
        points,
        verified_points: 10,
        self_verified_points: 10,
        unverified_points: 10,
        completed_tasks: 3,
        verified_completions: 1,
        active_tasks: 2,
        last_completed_at: "2026-12-01T10:00:00Z",
        children: [
          {
            tag_id: null,
            name: "Physical",
            category: "physical",
            points,
            verified_points: 10,
            self_verified_points: 10,
            unverified_points: 10,
            completed_tasks: 3,
            verified_completions: 1,
            active_tasks: 1,
            last_completed_at: "2026-12-01T10:00:00Z",
            children: [],
          },
        ],
      }}
      queued={[]}
      canConfirm={false}
      onConfirmed={() => {}}
    />,
  );
  expect(screen.getByLabelText("Soul Tree credit summary")).toBeInTheDocument();
  expect(screen.getByText("Verified: 10 pts")).toBeInTheDocument();
  expect(screen.getByText("Self-verified: 10 pts")).toBeInTheDocument();
  expect(screen.getByText("Unverified: 10 pts")).toBeInTheDocument();
  expect(screen.getByText(`Soul Tree Points · ${label}`)).toBeInTheDocument();
  expect(screen.getByText(`${points} pts`, { exact: true })).toBeInTheDocument();
  expect(screen.getByText("Recorded awards across all filters")).toBeInTheDocument();
  expect(screen.getByText(`Physical: ${points} counted · 10 verified`)).toBeInTheDocument();
});

const archived = {
  id: 3,
  title: "Run 5k",
  is_active: false,
  kind: "task",
  category: "mental",
  soul_tree_paths: [{ tag_id: 7, category: "mental", path: ["Reading", "Fiction"] }],
};

function bridgeAnswering(routes: Record<string, unknown>) {
  return vi.fn(async (url: string, init?: RequestInit) => {
    const key = `${init?.method ?? "GET"} ${url.replace("https://b.local", "")}`;
    if (!(key in routes))
      return new Response(JSON.stringify({ error: `unexpected ${key}` }), { status: 500 });
    return new Response(JSON.stringify(routes[key]));
  });
}

it("moves a completed task to another Soul Tree node, or asks Atma again", async () => {
  const fetchMock = bridgeAnswering({
    "GET /api/tasks/3": archived,
    "GET /api/tags": [{ id: 8, category: "physical", path: ["Endurance", "Running"] }],
    "POST /api/tasks/3/classification": { ...archived, category: "physical" },
  });
  vi.stubGlobal("fetch", fetchMock);
  const onReclassified = vi.fn();
  const manager = { ...conn, permissions: [...conn.permissions, "manage"] as Connection["permissions"] };
  render(
    <History
      conn={manager}
      completions={[waiting]}
      queued={[]}
      canConfirm={false}
      onConfirmed={() => {}}
      canManage
      onReclassified={onReclassified}
    />,
  );
  await userEvent.click(screen.getByRole("button", { name: "Change the Soul Tree node of Run 5k" }));
  expect(await screen.findByText("Mental → Reading → Fiction")).toBeInTheDocument();

  await userEvent.type(screen.getByPlaceholderText("e.g. algebra"), "running");
  await userEvent.click(screen.getByRole("button", { name: "Physical → Endurance → Running" }));
  await userEvent.click(screen.getByRole("button", { name: "Move here" }));
  await waitFor(() =>
    expect(onReclassified).toHaveBeenCalledWith(expect.objectContaining({ category: "physical" })),
  );
  const sent = fetchMock.mock.calls.find(([url]) => String(url).endsWith("/classification")) as unknown as [
    string,
    RequestInit,
  ];
  expect(JSON.parse(String(sent[1].body))).toEqual({ action: "set", tag_id: 8 });
  expect((sent[1].headers as Record<string, string>)["Idempotency-Key"]).toMatch(/^app:/);

  await userEvent.click(screen.getByRole("button", { name: "Change the Soul Tree node of Run 5k" }));
  await screen.findByText("Mental → Reading → Fiction");
  await userEvent.click(screen.getByRole("button", { name: "Suggest again" }));
  expect(onReclassified).toHaveBeenCalledTimes(1);
  expect(screen.getByRole("button", { name: "Confirm suggest again" })).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Confirm suggest again" }));
  await waitFor(() => expect(onReclassified).toHaveBeenCalledTimes(2));
  const last = fetchMock.mock.calls.at(-1) as unknown as [string, RequestInit];
  expect(JSON.parse(String(last[1].body))).toEqual({ action: "resuggest" });
});

it("offers no Soul Tree change without the manage permission", () => {
  render(
    <History conn={conn} completions={[waiting]} queued={[]} canConfirm={false} onConfirmed={() => {}} />,
  );
  expect(screen.queryByRole("button", { name: /Soul Tree node/ })).toBeNull();
});

it("shows a check-in under every category its points go to", async () => {
  const yoga = {
    ...waiting,
    id: 91,
    task_title: "Yoga",
    task_category: "physical",
    task_categories: ["physical", "mental"],
  };
  render(<History conn={conn} completions={[yoga]} queued={[]} canConfirm={false} onConfirmed={() => {}} />);
  expect(screen.getByText("Physical + Mental")).toBeInTheDocument();
});
