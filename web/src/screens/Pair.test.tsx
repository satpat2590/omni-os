import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { createTauriPlatformBridge, setPlatformForTest } from "../platform";
import { suggestedBridge } from "../store/connection";
import { offlineMessage, Pair, SignIn } from "./Pair";

afterEach(() => {
  setPlatformForTest(null);
  vi.unstubAllGlobals();
});

it("exports SignIn as an alias for Pair", () => {
  expect(SignIn).toBe(Pair);
});

it("pairs with a code and hands back the connection", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(
      async () =>
        new Response(
          JSON.stringify({
            connection_id: "c",
            name: "app",
            permissions: ["read"],
            credential: "k",
            rest_base: "",
          }),
          { status: 201 },
        ),
    ),
  );
  const onPaired = vi.fn();
  render(<Pair suggested="" onPaired={onPaired} />);
  await userEvent.type(screen.getByLabelText("Bridge address"), "bridge.local:8766");
  await userEvent.type(screen.getByLabelText("Pairing code"), "abcde-fghjk");
  await userEvent.click(screen.getByRole("button", { name: "Pair this device" }));
  expect(onPaired).toHaveBeenCalledWith(
    expect.objectContaining({ bridge: "https://bridge.local:8766", credential: "k" }),
  );
});

it("shows the bridge's refusal", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(JSON.stringify({ error: "That pairing code is wrong" }), { status: 400 })),
  );
  render(<Pair suggested="https://bridge.local" onPaired={() => {}} />);
  await userEvent.type(screen.getByLabelText("Pairing code"), "zzzzz-zzzzz");
  await userEvent.click(screen.getByRole("button", { name: "Pair this device" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("That pairing code is wrong");
});

it("defaults to password sign-in when auth/status enables it and can switch to pairing", async () => {
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    if (url.endsWith("/api/auth/status")) {
      return new Response(JSON.stringify({ password_login_enabled: true, pairing_enabled: true }), {
        status: 200,
      });
    }
    if (url.endsWith("/api/auth/login") && init?.method === "POST") {
      return new Response(
        JSON.stringify({
          connection_id: "sess-1",
          name: "web:owner",
          permissions: ["read", "check_in", "manage", "confirm"],
          credential: "tok-secret",
          username: "owner",
          display_name: "Owner",
          role: "owner",
          expires_at: "2027-01-01T00:00:00Z",
          mcp_url: "",
          rest_base: "",
        }),
        { status: 200 },
      );
    }
    return new Response(JSON.stringify({ error: "not found" }), { status: 404 });
  });
  vi.stubGlobal("fetch", fetchMock);

  const onPaired = vi.fn();
  render(<Pair suggested="https://bridge.local" onPaired={onPaired} />);

  expect(await screen.findByRole("heading", { name: "Sign in to Atma" })).toBeInTheDocument();
  expect(screen.queryByLabelText("Bridge address")).toBeNull();
  await userEvent.click(screen.getByRole("button", { name: "Change server" }));
  expect(screen.getByLabelText("Bridge address")).toBeInTheDocument();

  await userEvent.type(screen.getByLabelText("Username or email"), "owner");
  await userEvent.type(screen.getByLabelText("Password"), "correct-horse-battery");
  await userEvent.click(screen.getByRole("button", { name: "Sign in" }));

  await waitFor(() => {
    expect(onPaired).toHaveBeenCalledWith(
      expect.objectContaining({
        bridge: "https://bridge.local",
        credential: "tok-secret",
        username: "owner",
        role: "owner",
      }),
    );
  });

  // Switching to pairing mode reveals the one-time code form
  await userEvent.click(screen.getByRole("button", { name: "Pair with a one-time code" }));
  expect(screen.getByRole("heading", { name: "Connect to your Atma" })).toBeInTheDocument();
  expect(screen.getByLabelText("Pairing code")).toBeInTheDocument();
});

it("suggests the bridge that served the app", () => {
  expect(suggestedBridge({ origin: "https://b.local:8766", pathname: "/app/", protocol: "https:" })).toBe(
    "https://b.local:8766",
  );
  expect(suggestedBridge({ origin: "http://localhost:5173", pathname: "/", protocol: "http:" })).toBe("");
  expect(suggestedBridge({ origin: "tauri://localhost", pathname: "/app/", protocol: "tauri:" })).toBe("");
});

it("says what most likely fixes an unreachable bridge", () => {
  expect(offlineMessage("bridge.local:8766", false, false)).toContain("install its CA on this device");
  expect(offlineMessage("bridge.local:8766", true, false)).toContain("paste its CA fingerprint below");
  expect(offlineMessage("bridge.local:8766", true, true)).toContain(
    "doesn't match the pinned CA fingerprint",
  );
  expect(offlineMessage("http://127.0.0.1:8766", true, false)).toContain("Check that the bridge is running");
});

it("opens the CA pin field on Desktop when an unpinned https bridge can't be reached", async () => {
  const invoke = vi.fn(async (cmd: string) => {
    if (cmd === "lan_fetch") throw "Host request failed: invalid peer certificate: UnknownIssuer";
    return null;
  });
  setPlatformForTest(createTauriPlatformBridge(invoke as never));
  render(<Pair suggested="https://bridge.local:8766" onPaired={() => {}} />);
  expect(screen.queryByPlaceholderText("SHA256:AA:BB:CC:...")).not.toBeInTheDocument();
  await userEvent.type(screen.getByLabelText("Pairing code"), "abcde-fghjk");
  await userEvent.click(screen.getByRole("button", { name: "Pair this device" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("paste its CA fingerprint below");
  expect(screen.getByPlaceholderText("SHA256:AA:BB:CC:...")).toBeInTheDocument();
});
