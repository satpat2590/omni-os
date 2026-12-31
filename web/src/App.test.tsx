import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "./App";
import { api, type Connection, type SkillTree } from "./api/client";
import type { HostCapabilities } from "./api/host";
import { createWebPlatformBridge, setPlatformForTest } from "./platform";
import type { SoulTreeProps } from "./screens/SoulTree";
import { clearAll, hostScope, kv, saveCached } from "./store/db";

vi.mock("./screens/SoulTree", () => ({
  SoulTree: ({ credit, skillTree, onCreditChange }: SoulTreeProps) => (
    <div data-testid="soul-tree-stub">
      {credit} / {skillTree?.points}
      <button type="button" onClick={() => onCreditChange("trusted")}>
        Show trusted
      </button>
      <button type="button" onClick={() => onCreditChange("verified")}>
        Show verified
      </button>
    </div>
  ),
}));

const OWNER_CONN: Connection = {
  bridge: "https://host.example.test",
  credential: "tok-owner",
  connectionId: "conn-1",
  name: "web:owner",
  permissions: ["read", "check_in", "manage", "confirm"],
  role: "owner",
};

const PASSKEY_CONN: Connection = {
  bridge: "https://host.example.test",
  credential: "",
  connectionId: "conn-passkey",
  name: "laptop",
  permissions: ["read", "check_in", "manage", "confirm"],
  auth: "passkey",
};

const EMPTY_SKILL_TREE: SkillTree = {
  name: "Atma",
  credit: "all",
  points: 0,
  verified_points: 0,
  self_verified_points: 0,
  unverified_points: 0,
  completed_tasks: 0,
  verified_completions: 0,
  active_tasks: 0,
  last_completed_at: null,
  children: [],
};

const CAPS_WITH_RAGA: HostCapabilities = {
  api_version: 1,
  release: "0.4.0",
  commit: "abcdef1234",
  min_desktop_version: "0.4.0",
  capabilities: ["atma", "host"],
  installed_domains: [
    {
      slug: "raga",
      name: "Raga",
      builtin: false,
      has_web_view: true,
      desktop_bundle_id: "org.omnios.raga",
      status: "active",
    },
  ],
};

describe("App", () => {
  afterEach(async () => {
    cleanup();
    window.history.replaceState({}, "", "/");
    setPlatformForTest(null);
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    await clearAll();
  });

  it.each([OWNER_CONN, undefined])("keeps the exam link behind pairing ($name)", async (connection) => {
    window.history.replaceState({}, "", "/app/#/exams?exam=japanese&level=n5");
    setPlatformForTest({ ...createWebPlatformBridge(), loadConnection: async () => connection });
    vi.stubGlobal("fetch", async () => Response.json([]));
    const list = vi.spyOn(api, "listExams").mockResolvedValue([]);
    const load = vi.spyOn(api, "getSkillTree").mockResolvedValue(EMPTY_SKILL_TREE);
    render(<App />);
    if (connection) {
      await waitFor(() => expect(list).toHaveBeenCalled());
      // The app's first load reads the tree last. Unfinished, it would take a later test's mock.
      await waitFor(() => expect(load).toHaveBeenCalled());
    } else {
      await screen.findByRole("heading", { level: 1 });
      expect(list).not.toHaveBeenCalled();
    }
  });
  async function renderTree() {
    setPlatformForTest({ ...createWebPlatformBridge(), loadConnection: async () => OWNER_CONN });
    vi.stubGlobal("fetch", async () => Response.json([]));
    const load = vi.spyOn(api, "getSkillTree").mockResolvedValue({ ...EMPTY_SKILL_TREE, points: 30 });
    render(<App />);
    await screen.findByText("all / 30");
    return load;
  }

  it("keeps each filter with its points and ignores a superseded response", async () => {
    const load = await renderTree();
    let finish!: (tree: SkillTree) => void;
    const slow = new Promise<SkillTree>((resolve) => {
      finish = resolve;
    });
    load
      .mockReturnValueOnce(slow)
      .mockResolvedValueOnce({ ...EMPTY_SKILL_TREE, credit: "verified", points: 10 });

    await userEvent.click(screen.getByText("Show trusted"));
    expect(screen.getByTestId("soul-tree-stub")).toHaveTextContent("all / 30");
    await userEvent.click(screen.getByText("Show verified"));
    await screen.findByText("verified / 10");
    await act(async () => {
      finish({ ...EMPTY_SKILL_TREE, credit: "trusted", points: 20 });
      await slow;
    });
    expect(screen.getByTestId("soul-tree-stub")).toHaveTextContent("verified / 10");
  });

  it("keeps the previous projection when a filter fails, including on the next refresh", async () => {
    const load = await renderTree();
    load.mockRejectedValueOnce(new Error("No connection"));
    await userEvent.click(screen.getByText("Show verified"));
    await screen.findByText(/Could not change the Soul Tree filter/);
    expect(screen.getByTestId("soul-tree-stub")).toHaveTextContent("all / 30");
    act(() => {
      window.dispatchEvent(new Event("online"));
    });
    await waitFor(() => expect(load).toHaveBeenCalledTimes(3));
    expect(load).toHaveBeenLastCalledWith(OWNER_CONN, "all");

    load.mockResolvedValueOnce({ ...EMPTY_SKILL_TREE, credit: "verified", points: 10 });
    await userEvent.click(screen.getByText("Show verified"));
    await screen.findByText("verified / 10");
    expect(screen.queryByText(/Could not change the Soul Tree filter/)).toBeNull();
  });

  it("shows only ATMA and OMNI HOST in the rail and History instead of Raga on mobile even when Raga is installed", async () => {
    setPlatformForTest({
      ...createWebPlatformBridge(),
      loadConnection: async () => OWNER_CONN,
    });

    const fetchMock = vi.fn(async (url: string) => {
      if (url.includes("/api/host/capabilities")) {
        return new Response(JSON.stringify(CAPS_WITH_RAGA));
      }
      if (url.includes("/api/skill-tree")) {
        return new Response(JSON.stringify(EMPTY_SKILL_TREE));
      }
      if (url.includes("/api/tasks") || url.includes("/api/completions")) {
        return new Response(JSON.stringify([]));
      }
      return new Response("{}", { status: 404 });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);

    const mainNav = await screen.findByRole("navigation", { name: "Main" });
    const mobileNav = screen.getByRole("navigation", { name: "Mobile navigation" });

    await waitFor(() => {
      expect(fetchMock.mock.calls.some(([url]) => String(url).includes("/api/host/capabilities"))).toBe(true);
    });
    expect(await screen.findByTestId("soul-tree-stub")).toBeInTheDocument();

    for (const label of [
      "Soul Tree",
      "Dharma",
      "History",
      "Exams",
      "Host Overview",
      "Jobs & Ledger",
      "Plugins",
      "Odin",
      "Settings & Access",
    ]) {
      expect(within(mainNav).getByRole("button", { name: label })).toBeInTheDocument();
    }

    expect(within(mainNav).queryByText(/^Domains$/i)).not.toBeInTheDocument();
    expect(within(mainNav).queryByRole("button", { name: /Raga/i })).not.toBeInTheDocument();

    for (const label of ["Tree", "Dharma", "History", "Host"]) {
      expect(within(mobileNav).getByRole("button", { name: label })).toBeInTheDocument();
    }
    expect(within(mobileNav).queryByText(/^Domains$/i)).not.toBeInTheDocument();
    expect(within(mobileNav).queryByRole("button", { name: /Raga/i })).not.toBeInTheDocument();
  });

  it("keeps a saved passkey session in the offline cached view when startup whoami cannot reach the bridge", async () => {
    await kv.set("connection", PASSKEY_CONN);
    await saveCached(hostScope(PASSKEY_CONN), "skillTree", { ...EMPTY_SKILL_TREE, points: 12 });
    await saveCached(hostScope(PASSKEY_CONN), "tasks", []);
    await saveCached(hostScope(PASSKEY_CONN), "completions", []);
    setPlatformForTest(createWebPlatformBridge());
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        throw new TypeError("Failed to fetch");
      }),
    );

    render(<App />);

    expect(await screen.findByText("all / 12")).toBeInTheDocument();
    expect(screen.getByTestId("soul-tree-stub")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Sign in with a passkey" })).toBeNull();
    expect(screen.queryByRole("heading", { name: "Sign in to Atma" })).toBeNull();
    expect(screen.getByRole("navigation", { name: "Main" })).toBeInTheDocument();
  });
});
