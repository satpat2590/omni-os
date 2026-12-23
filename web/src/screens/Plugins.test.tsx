import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Connection, PluginConfig, PluginContract } from "../api/client";
import { Plugins } from "./Plugins";

const CONN: Connection = {
  bridge: "http://127.0.0.1:8788",
  credential: "tok",
  connectionId: "c1",
  name: "Test",
  permissions: ["read", "check_in", "manage"],
};

const WHOOP_PLUGIN: PluginConfig = {
  plugin_id: "whoop",
  display_name: "WHOOP",
  version: "2.0.0",
  description: "WHOOP telemetry",
  registered: true,
  enabled: false,
  managed_by: "atma",
  dokim_registered: true,
  streams: ["workouts"],
  poll_schedule: "every 15m",
  options: {},
  auth: { configured: false },
  atma_compat: { compatible: true },
  last_health_status: "auth_missing",
  last_health_detail: "missing token",
  last_health_at: null,
  last_sync_status: null,
  last_sync_at: null,
  last_sync_error: null,
};

const WHOOP_CONTRACT: PluginContract = {
  plugin_id: "whoop",
  version: "2.0.0",
  description: "WHOOP schemas",
  streams: [
    { stream: "workouts", description: "Workout sessions" },
    { stream: "recovery", description: "Recovery scores" },
  ],
  default_pull: { streams: ["workouts", "recovery"], poll_schedule: "every 15m" },
};

describe("Plugins screen", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("renders stream checkboxes, updates config, toggles enable, and checks health", async () => {
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      if (url.endsWith("/api/plugins") && (!init?.method || init.method === "GET")) {
        return new Response(JSON.stringify([WHOOP_PLUGIN]), { status: 200 });
      }
      if (url.endsWith("/api/plugins/contracts")) {
        return new Response(JSON.stringify([WHOOP_CONTRACT]), { status: 200 });
      }
      if (url.endsWith("/api/plugins/whoop/config") && init?.method === "PUT") {
        const body = JSON.parse(String(init.body));
        return new Response(
          JSON.stringify({ ...WHOOP_PLUGIN, streams: body.streams, poll_schedule: body.poll_schedule }),
          { status: 200 },
        );
      }
      if (url.endsWith("/api/plugins/whoop/enable") && init?.method === "POST") {
        return new Response(JSON.stringify({ ...WHOOP_PLUGIN, enabled: true }), { status: 200 });
      }
      if (url.endsWith("/api/plugins/whoop/health") && init?.method === "POST") {
        return new Response(
          JSON.stringify({
            plugin_id: "whoop",
            status: "ok",
            ok: true,
            detail: "connected",
            checked_at: "2026-12-06T12:00:00Z",
          }),
          { status: 200 },
        );
      }
      return new Response(JSON.stringify({ error: "not found" }), { status: 404 });
    });
    vi.stubGlobal("fetch", fetchMock);

    const onFlash = vi.fn();
    render(<Plugins conn={CONN} canManage={true} onFlash={onFlash} />);

    await screen.findByText("WHOOP");
    expect(screen.getByTestId("health-badge-whoop")).toHaveTextContent("Credentials needed");

    // Toggle recovery stream on and change refresh period
    fireEvent.click(screen.getByLabelText(/recovery/i));
    fireEvent.change(screen.getByLabelText("WHOOP refresh period"), { target: { value: "every 1h" } });
    fireEvent.click(screen.getByRole("button", { name: "Save settings" }));

    await waitFor(() => {
      expect(onFlash).toHaveBeenCalledWith("Saved WHOOP settings.");
    });

    // Enable plugin
    fireEvent.click(screen.getByRole("button", { name: "Disabled" }));
    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Enabled" })).toBeInTheDocument();
    });

    // Check health
    fireEvent.click(screen.getByRole("button", { name: "Check health" }));
    await waitFor(() => {
      expect(screen.getByTestId("health-badge-whoop")).toHaveTextContent("Healthy");
    });
  });

  it("shows a plugin that Omni polls as connected, with its settings locked", async () => {
    const managed = {
      ...WHOOP_PLUGIN,
      enabled: true,
      managed_by: "omni",
      auth: { configured: true },
      last_health_status: "ok",
      last_health_detail: "sync succeeded",
      last_sync_status: "ok",
      last_sync_at: "2026-12-22T12:00:00Z",
    };
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) =>
        url.endsWith("/api/plugins")
          ? new Response(JSON.stringify([managed]), { status: 200 })
          : new Response(JSON.stringify([WHOOP_CONTRACT]), { status: 200 }),
      ),
    );
    render(<Plugins conn={CONN} canManage={true} onFlash={vi.fn()} />);
    await screen.findByText("WHOOP");
    expect(screen.getByTestId("health-badge-whoop")).toHaveTextContent("Healthy");
    expect(screen.getByText("Last sync")).toBeInTheDocument();
    expect(screen.getByText(/Omni, on your host/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Enabled" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Save settings" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Check health" })).toBeEnabled();
  });

  it("shows read-only banner and disables controls when !canManage", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        if (url.endsWith("/api/plugins")) {
          return new Response(JSON.stringify([WHOOP_PLUGIN]), { status: 200 });
        }
        if (url.endsWith("/api/plugins/contracts")) {
          return new Response(JSON.stringify([WHOOP_CONTRACT]), { status: 200 });
        }
        return new Response(JSON.stringify({ error: "not found" }), { status: 404 });
      }),
    );

    render(<Plugins conn={CONN} canManage={false} onFlash={vi.fn()} />);
    await screen.findByText("WHOOP");

    expect(screen.getByRole("status")).toHaveTextContent(/Read-only connection/i);
    expect(screen.getByRole("button", { name: "Save settings" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Disabled" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Check health" })).toBeDisabled();
    expect(screen.getByLabelText("WHOOP refresh period")).toBeDisabled();
  });

  it("shows error banner when loading plugins fails", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({ error: "Bridge unavailable" }), { status: 503 })),
    );

    render(<Plugins conn={CONN} canManage={true} onFlash={vi.fn()} />);
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Bridge unavailable");
  });
});
