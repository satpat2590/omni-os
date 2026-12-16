import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Connection, ConnectionSummary, WebUser } from "../api/client";
import { Settings } from "./Settings";

const OWNER_CONN: Connection = {
  bridge: "https://bridge.local",
  credential: "secret-tok",
  connectionId: "conn-self",
  name: "web:owner",
  username: "owner",
  displayName: "Sanctuary Owner",
  role: "owner",
  permissions: ["read", "check_in", "manage", "confirm"],
};

const VIEWER_CONN: Connection = {
  bridge: "https://bridge.local",
  credential: "viewer-tok",
  connectionId: "conn-viewer",
  name: "web:partner",
  username: "partner",
  displayName: "Partner",
  role: "viewer",
  permissions: ["read"],
};

const CONNECTIONS: ConnectionSummary[] = [
  {
    id: "conn-self",
    name: "web:owner",
    permissions: ["read", "check_in", "manage", "confirm"],
    created_at: "2026-12-01T10:00:00Z",
    last_used_at: "2026-12-16T04:00:00Z",
    active: true,
    is_current: true,
  },
  {
    id: "conn-bot",
    name: "guide-agent",
    permissions: ["read", "check_in"],
    created_at: "2026-12-02T10:00:00Z",
    last_used_at: "2026-12-15T18:30:00Z",
    active: true,
    is_current: false,
  },
];

const USERS: WebUser[] = [
  {
    id: 1,
    username: "owner",
    display_name: "Sanctuary Owner",
    role: "owner",
    permissions: ["read", "check_in", "manage", "confirm"],
    is_active: true,
    created_at: "2026-12-01T10:00:00Z",
    updated_at: "2026-12-01T10:00:00Z",
    last_login_at: "2026-12-16T04:00:00Z",
  },
  {
    id: 2,
    username: "partner",
    display_name: "Accountability Partner",
    role: "viewer",
    permissions: ["read"],
    is_active: true,
    created_at: "2026-12-05T10:00:00Z",
    updated_at: "2026-12-05T10:00:00Z",
    last_login_at: null,
  },
];

describe("Settings screen", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it("lets the owner switch theme, revoke a guide, invite a viewer, disable a user, and sign out", async () => {
    let currentConnections = [...CONNECTIONS];
    let currentUsers = [...USERS];

    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      if (url.endsWith("/api/connections") && method === "GET") {
        return new Response(JSON.stringify(currentConnections), { status: 200 });
      }
      if (url.endsWith("/api/connections/conn-bot/revoke") && method === "POST") {
        currentConnections = currentConnections.map((c) =>
          c.id === "conn-bot" ? { ...c, active: false } : c,
        );
        return new Response(JSON.stringify({ revoked: true, connection_id: "conn-bot" }), { status: 200 });
      }
      if (url.endsWith("/api/auth/users") && method === "GET") {
        return new Response(JSON.stringify(currentUsers), { status: 200 });
      }
      if (url.endsWith("/api/auth/users") && method === "POST") {
        const body = JSON.parse(String(init?.body)) as {
          username: string;
          display_name?: string;
          role?: "owner" | "viewer";
        };
        const created: WebUser = {
          id: 3,
          username: body.username,
          display_name: body.display_name ?? "",
          role: body.role ?? "viewer",
          permissions: body.role === "owner" ? ["read", "check_in", "manage", "confirm"] : ["read"],
          is_active: true,
          created_at: "2026-12-16T05:00:00Z",
          updated_at: "2026-12-16T05:00:00Z",
          last_login_at: null,
        };
        currentUsers = [...currentUsers, created];
        return new Response(JSON.stringify(created), { status: 200 });
      }
      if (url.endsWith("/api/auth/users/partner/disable") && method === "POST") {
        currentUsers = currentUsers.map((u) => (u.username === "partner" ? { ...u, is_active: false } : u));
        return new Response(JSON.stringify({ disabled: true, username: "partner" }), { status: 200 });
      }
      if (url.endsWith("/api/plugins")) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      if (url.endsWith("/api/plugins/contracts")) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      return new Response(JSON.stringify({ error: "not found" }), { status: 404 });
    });
    vi.stubGlobal("fetch", fetchMock);

    const onThemeChange = vi.fn();
    const onSignOut = vi.fn();
    const onFlash = vi.fn();

    render(
      <Settings
        conn={OWNER_CONN}
        theme="dark"
        onThemeChange={onThemeChange}
        onSignOut={onSignOut}
        onFlash={onFlash}
      />,
    );

    // Wait for connections & accounts to load
    expect(await screen.findByText("guide-agent")).toBeInTheDocument();
    expect(await screen.findByText("Accountability Partner")).toBeInTheDocument();
    expect(screen.getByText("This device")).toBeInTheDocument();

    // Switch to Sunlit Conservatory light mode
    await userEvent.click(screen.getByRole("button", { name: /Sunlit Conservatory/i }));
    expect(onThemeChange).toHaveBeenCalledWith("light");

    // Revoke external guide
    await userEvent.click(screen.getByRole("button", { name: "Revoke guide-agent" }));
    await waitFor(() => expect(onFlash).toHaveBeenCalledWith("Revoked “guide-agent”."));

    // Invite a new viewer
    await userEvent.type(screen.getByLabelText("Username"), "mentor");
    await userEvent.type(screen.getByLabelText("Display name"), "Mentor");
    await userEvent.type(screen.getByLabelText("Password"), "strong-passphrase-123");
    await userEvent.click(screen.getByRole("button", { name: "Add account" }));
    await waitFor(() => expect(onFlash).toHaveBeenCalledWith("Saved account “mentor” (viewer)."));
    expect(await screen.findByText("@mentor")).toBeInTheDocument();

    // Disable partner account
    await userEvent.click(screen.getByRole("button", { name: "Disable partner" }));
    await waitFor(() =>
      expect(onFlash).toHaveBeenCalledWith("Disabled account “partner” and revoked its web sessions."),
    );

    // Sign out with confirmation
    await userEvent.click(screen.getByRole("button", { name: "Sign out" }));
    await userEvent.click(screen.getByRole("button", { name: "Yes, sign out" }));
    expect(onSignOut).toHaveBeenCalledTimes(1);
  });

  it("hides owner-only account management and revoke actions for viewers", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        if (url.endsWith("/api/connections"))
          return new Response(JSON.stringify(CONNECTIONS), { status: 200 });
        if (url.endsWith("/api/plugins")) return new Response(JSON.stringify([]), { status: 200 });
        if (url.endsWith("/api/plugins/contracts")) return new Response(JSON.stringify([]), { status: 200 });
        return new Response(JSON.stringify({ error: "forbidden" }), { status: 403 });
      }),
    );

    render(
      <Settings
        conn={VIEWER_CONN}
        theme="dark"
        onThemeChange={() => {}}
        onSignOut={() => {}}
        onFlash={() => {}}
      />,
    );

    expect(await screen.findByText("guide-agent")).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: /Invited Viewers/i })).toBeNull();
    expect(screen.queryByRole("button", { name: /Revoke/i })).toBeNull();
  });
});
