import { describe, expect, it, vi } from "vitest";
import swSource from "../public/sw.js?raw";

interface FakeCache {
  entries: Map<string, Response>;
  addAll: (urls: string[]) => Promise<void>;
  put: (req: Request | string, res: Response) => Promise<void>;
  match: (req: Request | string) => Promise<Response | undefined>;
}

function createFakeCaches(initial: Record<string, Record<string, Response>>) {
  const store = new Map<string, FakeCache>();
  const keyOf = (req: Request | string) => (typeof req === "string" ? req : req.url);

  const makeCache = (entries: Map<string, Response>): FakeCache => ({
    entries,
    async addAll(urls: string[]) {
      for (const u of urls) entries.set(u, new Response(`cached:${u}`, { status: 200 }));
    },
    async put(req: Request | string, res: Response) {
      entries.set(keyOf(req), res);
    },
    async match(req: Request | string) {
      return entries.get(keyOf(req));
    },
  });

  for (const [name, map] of Object.entries(initial)) {
    store.set(name, makeCache(new Map(Object.entries(map))));
  }

  return {
    store,
    api: {
      async open(name: string) {
        let hit = store.get(name);
        if (!hit) {
          hit = makeCache(new Map());
          store.set(name, hit);
        }
        return hit;
      },
      async keys() {
        return [...store.keys()];
      },
      async delete(name: string) {
        return store.delete(name);
      },
      async match(req: Request | string) {
        const k = keyOf(req);
        for (const c of store.values()) {
          const hit = c.entries.get(k);
          if (hit) return hit;
        }
        return undefined;
      },
    },
  };
}

describe("Atma service worker cache cleanup (OMNI-449)", () => {
  it("removes only older atma-shell-* caches and preserves sibling Bhasa and unrelated caches", async () => {
    const { store, api: cachesApi } = createFakeCaches({
      "atma-shell-v0": { "./index.html": new Response("old atma") },
      "atma-shell-v1": { "./index.html": new Response("current atma") },
      "bhasa-shell-v1": { "./index.html": new Response("current bhasa") },
      "unrelated-app-v3": { "./data.json": new Response("{}") },
    });

    const listeners: Record<string, Array<(e: unknown) => void>> = {};
    const selfMock = {
      location: new URL("https://host.example/app/sw.js"),
      skipWaiting: vi.fn(),
      clients: { claim: vi.fn(async () => undefined) },
      addEventListener(type: string, fn: (e: unknown) => void) {
        listeners[type] = listeners[type] ?? [];
        listeners[type].push(fn);
      },
    };

    const offlineFetch = vi.fn(async () => {
      throw new TypeError("offline");
    });
    const runSw = new Function("self", "caches", "fetch", swSource);
    runSw(selfMock, cachesApi, offlineFetch);

    const activateWaits: Promise<unknown>[] = [];
    for (const fn of listeners.activate ?? []) {
      fn({
        waitUntil(p: Promise<unknown>) {
          activateWaits.push(p);
        },
      });
    }
    await Promise.all(activateWaits);

    expect([...store.keys()].sort()).toEqual(["atma-shell-v1", "bhasa-shell-v1", "unrelated-app-v3"]);
    expect(selfMock.clients.claim).toHaveBeenCalledTimes(1);

    let offlineResp: Promise<Response> | undefined;
    for (const fn of listeners.fetch ?? []) {
      fn({
        request: { method: "GET", mode: "navigate", url: "https://host.example/app/" },
        respondWith(p: Promise<Response>) {
          offlineResp = p;
        },
      });
    }
    expect(offlineResp).toBeDefined();
    expect(await (await offlineResp)?.text()).toBe("current atma");
    expect(await store.get("bhasa-shell-v1")?.entries.get("./index.html")?.text()).toBe("current bhasa");
  });
});
