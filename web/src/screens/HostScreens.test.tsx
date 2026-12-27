import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Connection, SkillTree } from "../api/client";
import { CLIENT_VERSION, type HostCapabilities, type HostDomain } from "../api/host";
import { CommandPalette } from "../components/CommandPalette";
import { createTauriPlatformBridge, setPlatformForTest } from "../platform";
import { BhasaDomain } from "./BhasaDomain";
import { HostClassifier } from "./HostClassifier";
import { HostJobs } from "./HostJobs";
import { HostOverview } from "./HostOverview";
import { RagaDomain } from "./RagaDomain";

const OWNER_CONN: Connection = {
  bridge: "https://host.example.test",
  credential: "tok-owner",
  connectionId: "conn-1",
  name: "web:owner",
  permissions: ["read", "check_in", "manage", "confirm"],
  role: "owner",
};

const VIEWER_CONN: Connection = {
  bridge: "https://host.example.test",
  credential: "tok-viewer",
  connectionId: "conn-2",
  name: "web:viewer",
  permissions: ["read"],
  role: "viewer",
};

describe("Host Control, Raga & CommandPalette", () => {
  afterEach(() => {
    cleanup();
    setPlatformForTest(null);
    vi.unstubAllGlobals();
  });

  it("renders HostOverview health cards, update banner, and owner domain registration", async () => {
    let domains: HostDomain[] = [
      {
        slug: "atma",
        name: "Atma",
        description: "Personal growth & Soul Tree",
        builtin: true,
        path: "atma",
        job_count: 2,
        desktop_bundle_id: null,
        status: "active",
      },
    ];

    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        if (url.endsWith("/api/host/overview")) {
          return new Response(
            JSON.stringify({
              release: "0.4.0",
              commit: "abcdef1234567890",
              web_build: "abcdef1234567890",
              web_stale: false,
              domains_count: domains.length,
              jobs_count: 3,
              plugins_enabled: 2,
              monthly_spend_usd: 1.45,
              recent_failures: 0,
              database_ok: true,
              core_configured: true,
            }),
          );
        }
        if (url.endsWith("/api/host/domains") && (!init?.method || init.method === "GET")) {
          return new Response(JSON.stringify(domains));
        }
        if (url.endsWith("/api/host/domains") && init?.method === "POST") {
          const added = {
            slug: "raga",
            name: "Raga",
            description: "Audio studio",
            builtin: false,
            path: "raga",
            job_count: 1,
            desktop_bundle_id: "org.omnios.raga",
            status: "active",
          };
          domains = [...domains, added];
          return new Response(JSON.stringify(added), { status: 201 });
        }
        return new Response("{}", { status: 404 });
      }),
    );

    const caps: HostCapabilities = {
      api_version: 1,
      release: "0.4.0",
      commit: "abcdef1234",
      min_desktop_version: "0.5.0",
      host_name: "Home Studio",
      host_platform: "linux",
      capabilities: ["atma", "host"],
      installed_domains: [],
    };
    const onFlash = vi.fn();
    const onDomainsChanged = vi.fn();

    render(
      <HostOverview
        conn={OWNER_CONN}
        capabilities={caps}
        onNavigate={vi.fn()}
        onDomainsChanged={onDomainsChanged}
        onFlash={onFlash}
      />,
    );

    expect(await screen.findByText("0.4.0")).toBeInTheDocument();
    expect(screen.getByText("Home Studio")).toBeInTheDocument();
    expect(screen.getByText("linux")).toBeInTheDocument();
    expect(screen.getByText("$1.45")).toBeInTheDocument();
    // The web app is the host's own build, so it never asks to be updated.
    expect(screen.queryByText(/recommends client version/i)).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: /Register domain/i }));
    await userEvent.type(screen.getByLabelText("Slug"), "raga");
    await userEvent.type(screen.getByLabelText("Display name"), "Raga");
    await userEvent.click(screen.getByRole("button", { name: "Save domain" }));

    await waitFor(() => expect(onFlash).toHaveBeenCalledWith("Registered domain “Raga”."));
    expect(onDomainsChanged).toHaveBeenCalledTimes(1);
    expect(await screen.findByText("org.omnios.raga")).toBeInTheDocument();
  });

  it("renders HostJobs with owner Run now action and Run Ledger table", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        if (url.endsWith("/api/host/jobs")) {
          return new Response(
            JSON.stringify([
              {
                name: "daily-brief",
                domain: "atma",
                harness: "python",
                schedule: "0 8 * * *",
                monthly_usd: 2.5,
                enabled: true,
                last_status: "ok",
                last_run_at: "2026-12-16T08:00:00Z",
              },
              {
                name: "manual-script",
                domain: "raga",
                harness: "script",
                schedule: null,
                monthly_usd: null,
                enabled: true,
                last_status: null,
                last_run_at: null,
              },
            ]),
          );
        }
        if (url.includes("/api/host/ledger")) {
          return new Response(
            JSON.stringify([
              {
                id: 1,
                job_name: "daily-brief",
                domain: "atma",
                status: "ok",
                started_at: "2026-12-16T08:00:00Z",
                finished_at: "2026-12-16T08:00:02Z",
                duration_ms: 2100,
                cost_usd: 0.012,
                summary: "Generated morning brief",
              },
            ]),
          );
        }
        if (url.endsWith("/api/host/jobs/daily-brief/run") && init?.method === "POST") {
          return new Response(JSON.stringify({ name: "daily-brief", status: "ok", run_id: "r-42" }));
        }
        return new Response("{}", { status: 404 });
      }),
    );

    const onFlash = vi.fn();
    render(<HostJobs conn={OWNER_CONN} onFlash={onFlash} />);

    expect(await screen.findByText("Generated morning brief")).toBeInTheDocument();
    expect(screen.getByText("2.1s")).toBeInTheDocument();
    expect(screen.getByText("$0.012")).toBeInTheDocument();
    expect(screen.getByText("manual")).toBeInTheDocument();
    expect(screen.getByText("no budget cap")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Run daily-brief now" }));
    await waitFor(() => expect(onFlash).toHaveBeenCalledWith("Triggered job “daily-brief” (ok)."));
  });

  it("renders HostClassifier with API key configured badge and saves updates", async () => {
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      if (url.endsWith("/api/host/classifier") && (!init?.method || init.method === "GET")) {
        return new Response(
          JSON.stringify({
            mode: "static",
            provider: "ollama",
            endpoint: "http://127.0.0.1:11434",
            model: "",
            max_calls_per_pass: 8,
            share_growth_context: false,
            api_key_configured: true,
          }),
        );
      }
      if (url.endsWith("/api/host/classifier") && init?.method === "PATCH") {
        const body = JSON.parse(String(init.body));
        return new Response(
          JSON.stringify({
            mode: body.mode,
            provider: body.provider,
            endpoint: body.endpoint,
            model: body.model,
            max_calls_per_pass: body.max_calls_per_pass,
            share_growth_context: body.share_growth_context,
            api_key_configured: Boolean(body.api_key) || !body.clear_api_key,
          }),
        );
      }
      return new Response("{}", { status: 404 });
    });
    vi.stubGlobal("fetch", fetchMock);

    const onFlash = vi.fn();
    render(<HostClassifier conn={OWNER_CONN} onFlash={onFlash} />);

    expect(await screen.findByText("API key configured")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /Hybrid/i }));
    await userEvent.type(screen.getByPlaceholderText("Required for Hybrid and API modes"), "example-model");
    await userEvent.type(screen.getByPlaceholderText("Replace saved API key"), "next-token");
    await userEvent.click(screen.getByRole("button", { name: /Save settings/i }));
    await waitFor(() => expect(onFlash).toHaveBeenCalledWith("Saved Odin settings (hybrid)."));

    const patchCall = fetchMock.mock.calls.find(
      ([url, init]) => String(url).endsWith("/api/host/classifier") && init?.method === "PATCH",
    );
    expect(JSON.parse(String(patchCall?.[1]?.body))).toMatchObject({
      mode: "hybrid",
      model: "example-model",
      api_key: "next-token",
    });
  });

  it("updates the HostClassifier form when a destination change clears the key and consent", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        if (url.endsWith("/api/host/classifier") && (!init?.method || init.method === "GET")) {
          return new Response(
            JSON.stringify({
              mode: "hybrid",
              provider: "openrouter",
              endpoint: "https://openrouter.ai/api/v1",
              model: "example-model",
              max_calls_per_pass: 10,
              share_growth_context: true,
              api_key_configured: true,
            }),
          );
        }
        if (url.endsWith("/api/host/classifier") && init?.method === "PATCH") {
          const body = JSON.parse(String(init.body));
          return new Response(
            JSON.stringify({
              ...body,
              share_growth_context: false,
              api_key_configured: false,
            }),
          );
        }
        return new Response("{}", { status: 404 });
      }),
    );

    const onFlash = vi.fn();
    render(<HostClassifier conn={OWNER_CONN} onFlash={onFlash} />);

    expect(await screen.findByText("API key configured")).toBeInTheDocument();
    const endpointInput = screen.getByPlaceholderText("https://openrouter.ai/api/v1");
    await userEvent.clear(endpointInput);
    await userEvent.type(endpointInput, "https://api.example.test/v1");
    await userEvent.click(screen.getByRole("button", { name: /Save settings/i }));

    expect(await screen.findByText("No API key configured")).toBeInTheDocument();
    expect(screen.getByRole("checkbox", { name: /Share growth context/i })).not.toBeChecked();
  });

  it("asks the desktop app to update when the host needs a newer one", async () => {
    const invoke = vi.fn(async (cmd: string, args?: { req?: { url: string } }) => {
      if (cmd !== "lan_fetch") return null;
      const url = args?.req?.url ?? "";
      const body = url.endsWith("/api/host/overview")
        ? {
            release: "0.4.0",
            commit: "abc",
            web_build: "abc",
            web_stale: false,
            domains_count: 0,
            jobs_count: 0,
            plugins_enabled: 0,
            monthly_spend_usd: 0,
            recent_failures: 0,
            database_ok: true,
            core_configured: true,
          }
        : url.endsWith("/api/host/domains")
          ? []
          : {};
      return { status: 200, headers: {}, body: JSON.stringify(body) };
    });
    setPlatformForTest(createTauriPlatformBridge(invoke as never));
    const caps: HostCapabilities = {
      api_version: 1,
      release: "0.4.0",
      commit: "abc",
      min_desktop_version: "99.0.0",
      capabilities: ["atma", "host"],
      installed_domains: [],
    };
    render(
      <HostOverview
        conn={OWNER_CONN}
        capabilities={caps}
        onNavigate={vi.fn()}
        onDomainsChanged={vi.fn()}
        onFlash={vi.fn()}
      />,
    );
    expect(await screen.findByText(/recommends client version/i)).toHaveTextContent(
      `v99.0.0 or newer (running v${CLIENT_VERSION})`,
    );
  });

  it("renders RagaDomain listening summary and native launcher on Desktop", async () => {
    const summary = {
      available: true,
      configured: true,
      tracks_count: 420,
      recent_plays: [
        {
          track_name: "Raag Yaman",
          artist_name: "Studio Ensemble",
          played_at: "2026-12-16T09:00:00Z",
        },
      ],
      top_artists: [{ name: "Studio Ensemble", plays: 18 }],
      last_synced_at: "2026-12-16T09:05:00Z",
      desktop_bundle_id: "org.omnios.raga",
    };
    // On Desktop every bridge request goes through the shell's lan_fetch, never the webview's fetch.
    const invoke = vi.fn(async (cmd: string, args?: { req?: { url: string } }) => {
      if (cmd === "check_domain_app") {
        return { installed: true, path: "/Applications/Raga.app", platform: "macos" };
      }
      if (cmd === "launch_domain_app") {
        return { launched: true, detail: "Opened Raga Studio" };
      }
      if (cmd === "lan_fetch") {
        const found = args?.req?.url.endsWith("/api/host/domains/raga/summary");
        return { status: found ? 200 : 404, headers: {}, body: found ? JSON.stringify(summary) : "{}" };
      }
      return null;
    });
    setPlatformForTest(createTauriPlatformBridge(invoke as never));
    vi.stubGlobal("fetch", vi.fn());

    const onFlash = vi.fn();
    render(<RagaDomain conn={VIEWER_CONN} onFlash={onFlash} />);

    expect(await screen.findByText("420")).toBeInTheDocument();
    expect(screen.getByText("Raag Yaman")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: /Open Raga Studio/i }));
    await waitFor(() => expect(onFlash).toHaveBeenCalledWith("Opened Raga Studio"));
    expect(fetch).not.toHaveBeenCalled();
  });

  it("shows Windows-appropriate Raga install instructions when not installed on Windows", async () => {
    const summary = {
      available: false,
      configured: false,
      tracks_count: 0,
      recent_plays: [],
      top_artists: [],
      last_synced_at: null,
      desktop_bundle_id: "org.omnios.raga",
    };
    const invoke = vi.fn(async (cmd: string, args?: { req?: { url: string } }) => {
      if (cmd === "check_domain_app") {
        return { installed: false, path: null, platform: "windows" };
      }
      if (cmd === "lan_fetch") {
        const found = args?.req?.url.endsWith("/api/host/domains/raga/summary");
        return { status: found ? 200 : 404, headers: {}, body: found ? JSON.stringify(summary) : "{}" };
      }
      return null;
    });
    setPlatformForTest(createTauriPlatformBridge(invoke as never));
    vi.stubGlobal("fetch", vi.fn());

    render(<RagaDomain conn={VIEWER_CONN} onFlash={vi.fn()} />);

    expect(await screen.findByText(/Install Raga Desktop for Windows/i)).toBeInTheDocument();
    expect(screen.queryByText(/into Applications/i)).not.toBeInTheDocument();
    expect(screen.queryByText("org.omnios.raga")).not.toBeInTheDocument();
  });

  it("filters workspaces and Soul Tree leaves inside CommandPalette", async () => {
    const onNavigate = vi.fn();
    const onJumpToLeaf = vi.fn();
    const onClose = vi.fn();

    const tree: SkillTree = {
      name: "Atma",
      credit: "all",
      points: 50,
      verified_points: 50,
      self_verified_points: 0,
      unverified_points: 0,
      completed_tasks: 2,
      verified_completions: 2,
      active_tasks: 1,
      last_completed_at: null,
      children: [
        {
          tag_id: null,
          name: "Physical",
          category: "physical",
          points: 50,
          verified_points: 50,
          self_verified_points: 0,
          unverified_points: 0,
          completed_tasks: 2,
          verified_completions: 2,
          active_tasks: 1,
          last_completed_at: null,
          children: [
            {
              tag_id: 99,
              name: "Kettlebell Swings",
              category: "physical",
              points: 50,
              verified_points: 50,
              self_verified_points: 0,
              unverified_points: 0,
              completed_tasks: 2,
              verified_completions: 2,
              active_tasks: 1,
              last_completed_at: null,
              children: [],
            },
          ],
        },
      ],
    };

    render(
      <CommandPalette
        open
        onClose={onClose}
        onNavigate={onNavigate}
        onToggleTheme={vi.fn()}
        theme="dark"
        canManage
        skillTree={tree}
        onJumpToLeaf={onJumpToLeaf}
        domains={[
          {
            slug: "raga",
            name: "Raga",
            builtin: false,
            has_web_view: true,
            desktop_bundle_id: "org.omnios.raga",
            status: "active",
          },
        ]}
      />,
    );

    const input = screen.getByRole("searchbox", { name: "Search commands" });
    await userEvent.type(input, "Kettlebell");
    await userEvent.click(screen.getByRole("option", { name: /Kettlebell Swings/i }));

    expect(onJumpToLeaf).toHaveBeenCalledWith("tag:99");
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("renders BhasaDomain launcher card with mounted PWA link, readiness hints, and Dharma tasks", async () => {
    const summary = {
      available: true,
      configured: true,
      packs_count: 2,
      items_count: 55,
      due_count: 4,
      known_count: 8,
      active_pins_count: 1,
      sessions_count: 3,
      packs: [
        { pack_id: "ja", locale: "ja", version: "1.0.0", title: "Japanese Starter Pack", item_count: 34 },
      ],
      exam_readiness_hint: [
        {
          pack_id: "ja",
          level: "n5",
          total_items: 20,
          stable_items: 16,
          readiness_pct: 80,
          ready_for_atma_exam: true,
          note: "Practice stability meets readiness hint; sit an Atma Level Exam to verify stage progression.",
        },
      ],
      last_session_at: "2026-12-26T20:00:00Z",
      desktop_bundle_id: "org.omnios.bhasa",
      app_url: "/domains/bhasa/",
      app_mounted: true,
    };
    const invoke = vi.fn(async (cmd: string, args?: { req?: { url: string } }) => {
      if (cmd === "check_domain_app") {
        return { installed: false, path: null, platform: "macos" };
      }
      if (cmd === "lan_fetch") {
        const found = args?.req?.url.endsWith("/api/host/domains/bhasa/summary");
        return { status: found ? 200 : 404, headers: {}, body: found ? JSON.stringify(summary) : "{}" };
      }
      return null;
    });
    setPlatformForTest(createTauriPlatformBridge(invoke as never));
    vi.stubGlobal("fetch", vi.fn());

    const onNavigate = vi.fn();
    render(
      <BhasaDomain
        conn={VIEWER_CONN}
        tasks={[
          {
            id: 7,
            title: "Practice N5 Kanji",
            is_active: true,
            kind: "routine",
            soul_tree_paths: [{ tag_id: 1, category: "mental", path: ["languages", "japanese", "kanji"] }],
          },
        ]}
        onNavigate={onNavigate}
        onFlash={vi.fn()}
      />,
    );

    expect(await screen.findByText(/Japanese Starter Pack/)).toBeInTheDocument();
    expect(screen.getByText(/80% · Exam ready/)).toBeInTheDocument();
    expect(screen.getByText("Practice N5 Kanji")).toBeInTheDocument();
    const launch = screen.getByRole("link", { name: /Launch Bhasa App/i });
    expect(launch).toHaveAttribute("href", "https://host.example.test/domains/bhasa/");

    await userEvent.click(screen.getByRole("button", { name: /Open Atma Exams/i }));
    expect(onNavigate).toHaveBeenCalledWith("exams");
  });
});
