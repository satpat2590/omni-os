import { afterEach, describe, expect, it, vi } from "vitest";
import type { Connection } from "../api/client";
import {
  createTauriPlatformBridge,
  createWebPlatformBridge,
  getPlatform,
  type HostProfile,
  sanitizeProfileId,
  setPlatformForTest,
} from "./index";

describe("PlatformBridge", () => {
  afterEach(() => {
    setPlatformForTest(null);
    delete window.__TAURI_INTERNALS__;
    vi.unstubAllGlobals();
  });

  it("auto-detects web runtime when Tauri internals are absent", () => {
    const p = getPlatform();
    expect(p.runtime).toBe("web");
    expect(p.capabilities).toEqual({
      keychain: false,
      multiHost: false,
      nativeLauncher: false,
      pinnedLanCa: false,
    });
  });

  it("auto-detects desktop runtime when window.__TAURI_INTERNALS__ is present", () => {
    window.__TAURI_INTERNALS__ = { invoke: vi.fn() };
    const p = getPlatform();
    expect(p.runtime).toBe("desktop");
    expect(p.capabilities).toEqual({
      keychain: true,
      multiHost: true,
      nativeLauncher: true,
      pinnedLanCa: true,
    });
  });

  it("sanitizes profile IDs for Tauri keychain rules", () => {
    expect(sanitizeProfileId("Home.Local:8766 / owner")).toBe("home-local-8766-owner");
    expect(sanitizeProfileId("   ")).toBe("omni-host");
    expect(sanitizeProfileId("a".repeat(80)).length).toBe(64);
  });

  it("persists connections in IndexedDB on web runtime", async () => {
    const web = createWebPlatformBridge();
    const conn: Connection = {
      bridge: "https://bridge.example.test",
      credential: "secret-123",
      connectionId: "conn-1",
      name: "web:owner",
      permissions: ["read", "manage"],
      username: "owner",
      role: "owner",
    };
    await web.saveConnection(conn);
    expect(await web.loadConnection()).toEqual(conn);
    const profiles = await web.listProfiles();
    expect(profiles).toHaveLength(1);
    expect(profiles[0]?.bridge).toBe("https://bridge.example.test");

    await web.forgetConnection();
    expect(await web.loadConnection()).toBeUndefined();
  });

  it("matches exact Tauri 2 IPC commands and keeps secrets strictly in keychain", async () => {
    const secrets = new Map<string, string>();
    let profiles: HostProfile[] = [];

    const invoke = vi.fn(async (cmd: string, args?: Record<string, unknown>) => {
      switch (cmd) {
        case "keychain_set_secret":
          secrets.set(String(args?.profileId), String(args?.secret));
          return undefined;
        case "keychain_get_secret":
          return secrets.get(String(args?.profileId)) ?? null;
        case "keychain_delete_secret":
          secrets.delete(String(args?.profileId));
          return undefined;
        case "profiles_list":
          return profiles;
        case "profiles_upsert": {
          const p = args?.profile as HostProfile;
          // Security invariant: profiles.json must never contain a credential/secret field
          expect("credential" in p).toBe(false);
          expect("secret" in p).toBe(false);
          profiles = [...profiles.filter((x) => x.id !== p.id), p];
          return profiles;
        }
        case "profiles_set_active": {
          const id = String(args?.profileId);
          profiles = profiles.map((p) => ({ ...p, is_active: p.id === id }));
          return profiles;
        }
        case "profiles_delete": {
          const id = String(args?.profileId);
          profiles = profiles.filter((p) => p.id !== id);
          return profiles;
        }
        case "lan_fetch":
          return {
            status: 200,
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ ok: true }),
          };
        case "check_domain_app":
          return { installed: true, path: "/Applications/Raga.app", platform: "macos" };
        case "launch_domain_app":
          return { launched: true, detail: "Opened Raga" };
        default:
          throw new Error(`Unexpected command: ${cmd}`);
      }
    });

    const desktop = createTauriPlatformBridge(invoke as never);
    await desktop.saveConnection({
      bridge: "https://home.local:8766",
      credential: "super-secret-token",
      connectionId: "conn-99",
      name: "desktop:owner",
      permissions: ["read", "manage", "confirm"],
      username: "owner",
      displayName: "Studio Owner",
      role: "owner",
      label: "Home Host",
      caFingerprint: "SHA256:AA:BB:CC",
    });

    const loaded = await desktop.loadConnection();
    expect(loaded).toMatchObject({
      bridge: "https://home.local:8766",
      credential: "super-secret-token",
      label: "Home Host",
      caFingerprint: "SHA256:AA:BB:CC",
      role: "owner",
    });

    // Routes through lan_fetch when caFingerprint is set
    const res = await desktop.fetchJson("https://home.local:8766/api/host/overview", {
      method: "GET",
      caFingerprint: "SHA256:AA:BB:CC",
    });
    expect(res.ok).toBe(true);
    expect(JSON.parse(res.text)).toEqual({ ok: true });
    expect(invoke).toHaveBeenCalledWith("lan_fetch", {
      req: expect.objectContaining({
        url: "https://home.local:8766/api/host/overview",
        method: "GET",
        ca_fingerprint: "SHA256:AA:BB:CC",
      }),
    });

    // An unpinned request goes through lan_fetch too: the webview's fetch would need CORS for its origin
    vi.stubGlobal("fetch", vi.fn());
    await desktop.fetchJson("http://127.0.0.1:8766/api/auth/status");
    expect(fetch).not.toHaveBeenCalled();
    expect(invoke).toHaveBeenLastCalledWith("lan_fetch", {
      req: expect.not.objectContaining({ ca_fingerprint: expect.anything() }),
    });
    expect(invoke).toHaveBeenLastCalledWith("lan_fetch", {
      req: expect.objectContaining({ url: "http://127.0.0.1:8766/api/auth/status", method: "GET" }),
    });

    // Native domain app check & launch
    expect(await desktop.checkDomainApp("org.omnios.raga")).toEqual({
      installed: true,
      path: "/Applications/Raga.app",
      platform: "macos",
    });
    expect(await desktop.launchDomainApp("org.omnios.raga", "https://home.local:8766")).toEqual({
      launched: true,
      detail: "Opened Raga",
    });

    await desktop.forgetConnection();
    expect(await desktop.loadConnection()).toBeUndefined();
    expect(secrets.size).toBe(0);
  });
});
