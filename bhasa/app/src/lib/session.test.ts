import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { detectConnection, isMountedInOmni, loadSessionState, saveStandaloneConnection } from "./session";
import { clearBhasaStorage, type HostConnection } from "./storage";

function seedOmniConnection(conn: Omit<HostConnection, "source">): Promise<void> {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open("atma", 1);
    req.onupgradeneeded = () => {
      if (!req.result.objectStoreNames.contains("kv")) {
        req.result.createObjectStore("kv");
      }
    };
    req.onsuccess = () => {
      const db = req.result;
      const tx = db.transaction("kv", "readwrite");
      tx.objectStore("kv").put(conn, "connection");
      tx.oncomplete = () => {
        db.close();
        resolve();
      };
      tx.onerror = () => {
        db.close();
        reject(tx.error);
      };
    };
    req.onerror = () => reject(req.error);
  });
}

describe("Bhasa session detection", () => {
  beforeEach(async () => {
    await clearBhasaStorage();
    window.history.replaceState({}, "", "/");
    vi.restoreAllMocks();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("detects /domains/bhasa/ mount path", () => {
    expect(isMountedInOmni("/domains/bhasa")).toBe(true);
    expect(isMountedInOmni("/domains/bhasa/")).toBe(true);
    expect(isMountedInOmni("/")).toBe(false);
    expect(isMountedInOmni("/app/")).toBe(false);
  });

  it("opens in standalone local mode with bundled packs when neither standalone nor mounted session exists", async () => {
    const state = await loadSessionState();
    expect(state.phase).toBe("local");
    expect(state.connection?.bridge).toBe("local://bhasa");
    expect(state.packs.map((p) => p.pack_id)).toEqual(["ja", "hi"]);
  });

  it("reuses same-origin Omni host connection when mounted at /domains/bhasa/", async () => {
    await seedOmniConnection({
      bridge: "https://host.example",
      credential: "",
      connectionId: "conn-1",
      name: "Omni Browser",
      permissions: ["read", "manage"],
      auth: "passkey",
    });
    window.history.replaceState({}, "", "/domains/bhasa/");

    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      expect(init?.credentials).toBe("same-origin");
      const headers = (init?.headers ?? {}) as Record<string, string>;
      expect(headers["X-Atma-Connection"]).toBe("conn-1");
      if (url.endsWith("/api/bhasa/packs")) {
        return new Response(
          JSON.stringify([
            {
              pack_id: "ja",
              locale: "ja",
              version: "1.1.0",
              title: "Japanese",
              content_hash: "sha256:1",
              item_count: 42,
            },
          ]),
          { status: 200 },
        );
      }
      if (url.endsWith("/api/tasks")) {
        return new Response(
          JSON.stringify([
            {
              id: 104,
              title: "Learn the Hiragana alphabet",
              is_active: true,
              kind: "task",
              classification: { node_id: "mental/languages/japanese/hiragana" },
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
          due_count: 2,
          exam_readiness_hint: [],
        }),
        { status: 200 },
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    const detected = await detectConnection();
    expect(detected?.source).toBe("omni-host");
    const state = await loadSessionState();
    expect(state.phase).toBe("connected");
    expect(state.mounted).toBe(true);
    expect(state.packs).toHaveLength(1);
    expect(state.diagnostics?.due_count).toBe(2);
    expect(state.dharmaTasks.map((t) => t.id)).toEqual([104]);
  });

  it("falls back to cached packs on offline failure and surfaces errors on 500", async () => {
    await saveStandaloneConnection({
      bridge: "https://host.example",
      credential: "tok-1",
      connectionId: "conn-2",
      name: "Bhasa PWA",
      permissions: ["read"],
      auth: "bearer",
      source: "bhasa",
    });

    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        if (url.endsWith("/api/bhasa/packs")) {
          return new Response(
            JSON.stringify([
              {
                pack_id: "hi",
                locale: "hi",
                version: "1.1.0",
                title: "Hindi",
                content_hash: "sha256:2",
                item_count: 30,
              },
            ]),
            { status: 200 },
          );
        }
        return new Response("{}", { status: 404 });
      }),
    );
    const connected = await loadSessionState();
    expect(connected.phase).toBe("connected");

    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        throw new TypeError("network down");
      }),
    );
    const offline = await loadSessionState();
    expect(offline.phase).toBe("offline");
    expect(offline.packs.map((p) => p.pack_id)).toEqual(["hi"]);

    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({ error: "Database unavailable" }), { status: 503 })),
    );
    const errored = await loadSessionState();
    expect(errored.phase).toBe("error");
    expect(errored.error).toBe("Database unavailable");
  });
});
