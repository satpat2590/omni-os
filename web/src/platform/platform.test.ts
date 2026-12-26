import { afterEach, describe, expect, it, vi } from "vitest";
import tauriConfig from "../../src-tauri/tauri.conf.json";
import type { Connection } from "../api/client";
import { cachedRead, clearAll, hostScope, kv, queueStore } from "../store/db";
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
      localNotifications: typeof Notification !== "undefined",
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
      localNotifications: true,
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

  it("limits desktop webview connections to the app and Tauri IPC", () => {
    // Bridge traffic, including loopback, goes through the native lan_fetch command.
    const sources = tauriConfig.app.security.csp
      .split(";")
      .map((directive) => directive.trim().split(/\s+/))
      .find(([name]) => name === "connect-src");
    expect(sources?.slice(1).sort()).toEqual(["'self'", "http://ipc.localhost", "ipc:"]);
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
        case "notify_show":
          return undefined;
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

  it("falls back to IndexedDB when the mobile shell has no OS keychain", async () => {
    await clearAll();
    let profiles: HostProfile[] = [];
    const invoke = vi.fn(async (cmd: string, args?: Record<string, unknown>) => {
      switch (cmd) {
        case "keychain_set_secret":
        case "keychain_get_secret":
          throw new Error("OS keychain is unavailable on this platform");
        case "keychain_delete_secret":
          // Matches UnavailableKeyringStore::delete: Ok(()) without touching IndexedDB.
          return undefined;
        case "profiles_list":
          return profiles;
        case "profiles_upsert": {
          const p = args?.profile as HostProfile;
          profiles = [...profiles.filter((x) => x.id !== p.id), p];
          return profiles;
        }
        case "profiles_set_active":
          return profiles;
        case "profiles_delete":
          profiles = profiles.filter((p) => p.id !== String(args?.profileId));
          return profiles;
        default:
          throw new Error(`Unexpected command: ${cmd}`);
      }
    });

    const mobile = createTauriPlatformBridge(invoke as never);
    const conn: Connection = {
      bridge: "https://phone.local:8766",
      credential: "mobile-secret",
      connectionId: "conn-mobile",
      name: "desktop:owner",
      permissions: ["read"],
    };
    await mobile.saveConnection(conn);
    const saved = (await mobile.listProfiles())[0];
    expect(saved).toBeDefined();
    const secretKey = `tauri-mobile-secret:${saved?.id}`;
    expect(await kv.get<string>(secretKey)).toBe("mobile-secret");
    expect(await mobile.loadConnection()).toMatchObject({ credential: "mobile-secret" });

    await mobile.forgetConnection();
    expect(await kv.get<string>(secretKey)).toBeUndefined();
    expect(await mobile.loadConnection()).toBeUndefined();

    await mobile.saveConnection(conn);
    const again = (await mobile.listProfiles())[0];
    const againKey = `tauri-mobile-secret:${again?.id}`;
    expect(await kv.get<string>(againKey)).toBe("mobile-secret");
    await mobile.deleteProfile(again?.id ?? "");
    expect(await kv.get<string>(againKey)).toBeUndefined();
  });

  it("never updates the web app itself, and asks the desktop shell's updater", async () => {
    const web = createWebPlatformBridge();
    expect(await web.checkForUpdate()).toMatchObject({ configured: false, available: null });
    await expect(web.installUpdate()).rejects.toThrow("updates when its host deploys");

    const status = { configured: true, current_version: "0.0.12", available: null };
    const invoke = vi.fn(async (cmd: string) => (cmd === "updater_check" ? status : undefined));
    const desktop = createTauriPlatformBridge(invoke as never);
    expect(await desktop.checkForUpdate()).toEqual(status);
    await desktop.installUpdate();
    expect(invoke.mock.calls.map(([cmd]) => cmd)).toEqual(["updater_check", "updater_install"]);
  });

  it("forgets only the unpaired host's offline data on desktop", async () => {
    await clearAll();
    const home: HostProfile = {
      id: "home",
      label: "Home",
      bridge: "https://home.local:8766",
      username: "owner",
      permissions: ["read"],
      is_active: true,
    };
    const lab: HostProfile = {
      ...home,
      id: "lab",
      label: "Lab",
      bridge: "https://lab.local:8766",
      is_active: false,
    };
    let profiles = [home, lab];
    const invoke = vi.fn(async (cmd: string, args?: Record<string, unknown>) => {
      if (cmd === "profiles_list") return profiles;
      if (cmd === "keychain_delete_secret") return undefined;
      if (cmd === "profiles_delete") {
        profiles = profiles.filter((p) => p.id !== args?.profileId);
        return profiles;
      }
      throw new Error(`Unexpected command: ${cmd}`);
    });
    const offline = () => true;
    for (const p of [home, lab]) {
      await cachedRead(hostScope(p), "tasks", async () => [p.label], offline);
      await queueStore.put({
        requestId: `app:${p.id}`,
        scope: hostScope(p),
        taskId: 1,
        queuedAt: "",
        attempts: 0,
      });
    }

    await createTauriPlatformBridge(invoke as never).forgetConnection();

    const fail = () => Promise.reject(new Error("offline"));
    await expect(cachedRead(hostScope(home), "tasks", fail, offline)).rejects.toThrow("offline");
    expect((await cachedRead(hostScope(lab), "tasks", fail, offline)).value).toEqual(["Lab"]);
    expect((await queueStore.all<{ requestId: string }>()).map((i) => i.requestId)).toEqual(["app:lab"]);
    await clearAll();
  });

  it("removing a desktop profile keeps data that another profile on the same host still uses", async () => {
    await clearAll();
    const home: HostProfile = {
      id: "home",
      label: "Home",
      bridge: "https://home.local:8766",
      username: "owner",
      permissions: ["read"],
      is_active: true,
    };
    const twin: HostProfile = { ...home, id: "home-2", label: "Home again", is_active: false };
    const lab: HostProfile = { ...home, id: "lab", bridge: "https://lab.local:8766", is_active: false };
    let profiles = [home, twin, lab];
    const invoke = vi.fn(async (cmd: string, args?: Record<string, unknown>) => {
      if (cmd === "profiles_list") return profiles;
      if (cmd === "profiles_delete") {
        profiles = profiles.filter((p) => p.id !== args?.profileId);
        return profiles;
      }
      throw new Error(`Unexpected command: ${cmd}`);
    });
    const desktop = createTauriPlatformBridge(invoke as never);
    for (const p of [home, lab]) {
      await queueStore.put({
        requestId: `app:${p.id}`,
        scope: hostScope(p),
        taskId: 1,
        queuedAt: "",
        attempts: 0,
      });
    }
    const ids = async () => (await queueStore.all<{ requestId: string }>()).map((i) => i.requestId).sort();

    await desktop.deleteProfile("home-2");
    expect(await ids()).toEqual(["app:home", "app:lab"]);
    await desktop.deleteProfile("lab");
    expect(await ids()).toEqual(["app:home"]);
    await clearAll();
  });
});
