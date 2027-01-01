import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { isTauriDesktop } from "./desktop";
import { detectConnection, disconnectSession, loadSessionState, saveStandaloneConnection } from "./session";
import { bhasaKv, clearBhasaStorage, type HostConnection } from "./storage";

function installMockTauri(options: {
  launcherHost?: { host_url: string | null; error: string | null; launched_from_omni: boolean };
  keychain?: Map<string, string>;
}) {
  const keychain = options.keychain ?? new Map<string, string>();
  const invoke = vi.fn(async (cmd: string, args?: Record<string, unknown>) => {
    switch (cmd) {
      case "bhasa_launcher_host":
        return (
          options.launcherHost ?? {
            host_url: null,
            error: null,
            launched_from_omni: false,
          }
        );
      case "bhasa_validate_bridge_origin": {
        const raw = String(args?.url ?? "").trim();
        if (!raw.startsWith("https://") && !raw.startsWith("http://127.0.0.1")) {
          throw new Error("Remote Omni hosts must use https://");
        }
        return raw.replace(/\/+$/, "");
      }
      case "bhasa_keychain_get":
        return keychain.get(String(args?.accountId ?? "")) ?? null;
      case "bhasa_keychain_set":
        keychain.set(String(args?.accountId ?? ""), String(args?.secret ?? ""));
        return undefined;
      case "bhasa_keychain_delete":
        keychain.delete(String(args?.accountId ?? ""));
        return undefined;
      case "bhasa_fetch": {
        // Stands in for the native client: the stubbed fetch plays the host.
        const req = args?.req as { url: string; headers: Record<string, string> };
        const res = await fetch(req.url, { headers: req.headers });
        return { status: res.status, headers: {}, body_base64: btoa(await res.text()) };
      }
      default:
        throw new Error(`Unexpected command: ${cmd}`);
    }
  });
  window.__TAURI_INTERNALS__ = {
    invoke: invoke as unknown as <T>(cmd: string, args?: Record<string, unknown>) => Promise<T>,
  };
  return { invoke, keychain };
}

describe("Bhasa Tauri desktop shell integration (OMNI-443)", () => {
  beforeEach(async () => {
    await clearBhasaStorage();
    delete window.__TAURI_INTERNALS__;
    vi.restoreAllMocks();
  });

  afterEach(() => {
    delete window.__TAURI_INTERNALS__;
    vi.unstubAllGlobals();
  });

  it("handles missing or invalid OMNI_HOST_URL from the Omni launcher", async () => {
    installMockTauri({
      launcherHost: {
        host_url: null,
        error: "Remote Omni hosts must use https:// (http:// is loopback-only)",
        launched_from_omni: true,
      },
    });
    expect(isTauriDesktop()).toBe(true);

    const state = await loadSessionState();
    expect(state.desktop).toBe(true);
    expect(state.phase).toBe("unconfigured");
    expect(state.launcherError).toMatch(/https:\/\//);
    expect(state.error).toMatch(/https:\/\//);
  });

  it("stores credentials in OS keychain, supports offline start, relaunch reconnection, and sign-out", async () => {
    const keychain = new Map<string, string>();
    installMockTauri({
      launcherHost: {
        host_url: "https://omni.example.test:8765",
        error: null,
        launched_from_omni: true,
      },
      keychain,
    });

    await saveStandaloneConnection({
      bridge: "https://omni.example.test:8765",
      credential: "secret-desktop-token",
      connectionId: "conn-desktop-1",
      name: "Bhasa Desktop",
      permissions: ["read", "manage", "confirm"],
      auth: "bearer",
      source: "bhasa",
    });

    // Secret lives in OS keychain, never in IndexedDB.
    const storedMeta = await bhasaKv.get<HostConnection>("connection");
    expect(storedMeta?.credential).toBe("");
    expect(keychain.get("primary")).toBe("secret-desktop-token");

    // Relaunch hydrates credential from OS keychain and connects.
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        const headers = (init?.headers ?? {}) as Record<string, string>;
        expect(headers.Authorization).toBe("Bearer secret-desktop-token");
        if (url.endsWith("/api/bhasa/packs")) {
          return new Response(
            JSON.stringify([
              {
                pack_id: "ja",
                locale: "ja",
                version: "1.1.0",
                title: "Japanese Starter Pack",
                content_hash: "sha256:abc",
                item_count: 42,
              },
            ]),
            { status: 200 },
          );
        }
        return new Response(
          JSON.stringify({
            owner_id: "1",
            pack_id: null,
            known_item_ids: [],
            due_count: 1,
            exam_readiness_hint: [],
          }),
          { status: 200 },
        );
      }),
    );

    const reconnected = await loadSessionState();
    expect(reconnected.phase).toBe("connected");
    expect(reconnected.packs).toHaveLength(1);

    // Offline start serves cached packs without dropping keychain credentials.
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        throw new TypeError("offline");
      }),
    );
    const offline = await loadSessionState();
    expect(offline.phase).toBe("offline");
    expect(offline.packs.map((p) => p.pack_id)).toEqual(["ja"]);
    expect(keychain.get("primary")).toBe("secret-desktop-token");

    // Sign-out wipes both OS keychain and IndexedDB.
    await disconnectSession();
    expect(keychain.has("primary")).toBe(false);
    expect(await detectConnection()).toBeNull();
  });
});
