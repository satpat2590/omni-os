import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Connection } from "../api/client";
import { cachedRead, clearAll, clearScope, hostScope, kv, queueStore } from "./db";
import { checkIn, pending, replay } from "./queue";

const conn: Connection = {
  bridge: "https://b.local",
  credential: "cred",
  connectionId: "c",
  name: "phone",
  permissions: ["read", "check_in"],
};
const task = { id: 7, title: "Run 5k" };

function keyOf(call: unknown[]) {
  return ((call[1] as RequestInit).headers as Record<string, string>)["Idempotency-Key"];
}

beforeEach(async () => {
  await clearAll();
  vi.unstubAllGlobals();
});

describe("check-in queue", () => {
  it("sends at once when the bridge answers, leaving nothing queued", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response(JSON.stringify({ message: "Recorded 30 points", task_id: 7, points_earned: 30 })),
      ),
    );
    const result = await checkIn(conn, task, "felt good", 4);
    expect(result).toMatchObject({ status: "sent", receipt: { message: "Recorded 30 points" } });
    expect(await pending(conn)).toEqual([]);
  });

  it("queues offline and replays with the same request id", async () => {
    const down = vi.fn(async () => {
      throw new TypeError("offline");
    });
    vi.stubGlobal("fetch", down);
    expect(await checkIn(conn, task, "felt good")).toEqual({ status: "queued" });
    const [queued] = await pending(conn);
    expect(queued).toMatchObject({ taskId: 7, notes: "felt good", attempts: 1 });
    const firstKey = keyOf(down.mock.calls[0] as unknown[]);
    expect(firstKey).toBe(queued?.requestId);

    expect(await replay(conn)).toEqual({ sent: 0, refused: [], remaining: 1 });

    const up = vi.fn(
      async () => new Response(JSON.stringify({ message: "ok", task_id: 7, points_earned: 0 })),
    );
    vi.stubGlobal("fetch", up);
    expect(await replay(conn)).toEqual({ sent: 1, refused: [], remaining: 0 });
    expect(keyOf(up.mock.calls[0] as unknown[])).toBe(firstKey);
    expect(await pending(conn)).toEqual([]);
  });

  it("keeps a check-in the bridge failed on, and drops one it refused", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({ error: "busy" }), { status: 503 })),
    );
    expect(await checkIn(conn, task, "")).toEqual({ status: "queued" });
    expect(await replay(conn)).toEqual({ sent: 0, refused: [], remaining: 1 });
    expect((await pending(conn))[0]?.attempts).toBe(2);

    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({ error: "This task is archived" }), { status: 409 })),
    );
    const result = await replay(conn);
    expect(result.sent).toBe(0);
    expect(result.refused[0]?.error).toBe("This task is archived");
    expect(await pending(conn)).toEqual([]);
  });

  it("keeps a passkey check-in when the session has expired", async () => {
    const passkey: Connection = { ...conn, credential: "", auth: "passkey" };
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response(JSON.stringify({ error: "Valid Atma connection required" }), { status: 401 }),
      ),
    );
    await expect(checkIn(passkey, task, "later")).rejects.toMatchObject({ status: 401 });
    expect((await pending(passkey)).map((item) => item.notes)).toEqual(["later"]);
  });

  it("refuses at once, without queueing, what the bridge will never accept", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({ error: "Not permitted" }), { status: 403 })),
    );
    await expect(checkIn(conn, task, "")).rejects.toThrow("Not permitted");
    expect(await pending(conn)).toEqual([]);
  });

  it("sends the occurrence time so a replayed check-in keeps its original day", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        throw new TypeError("offline");
      }),
    );
    expect(await checkIn(conn, task, "felt good")).toEqual({ status: "queued" });
    const [queued] = await pending(conn);
    expect(queued?.occurredAt).toBe(queued?.queuedAt);

    const sent: Record<string, unknown>[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (_url: unknown, init: RequestInit) => {
        sent.push(JSON.parse(init.body as string) as Record<string, unknown>);
        return new Response(JSON.stringify({ message: "ok", task_id: 7, points_earned: 0 }));
      }),
    );
    expect(await replay(conn)).toEqual({ sent: 1, refused: [], remaining: 0 });
    expect(sent[0]).toMatchObject({ notes: "felt good", occurred_at: queued?.queuedAt });
  });

  it("falls back to queuedAt for a check-in queued before the occurrence field existed", async () => {
    await queueStore.put({
      requestId: "app:legacy",
      taskId: 7,
      taskTitle: "Run 5k",
      notes: "old",
      queuedAt: "2026-12-05T15:00:00.000Z",
      attempts: 0,
    });
    const sent: Record<string, unknown>[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (_url: unknown, init: RequestInit) => {
        sent.push(JSON.parse(init.body as string) as Record<string, unknown>);
        return new Response(JSON.stringify({ message: "ok", task_id: 7, points_earned: 0 }));
      }),
    );
    expect(await replay(conn)).toEqual({ sent: 1, refused: [], remaining: 0 });
    expect(sent[0]).toMatchObject({ occurred_at: "2026-12-05T15:00:00.000Z" });
  });

  it("replays a check-in only to the host it was queued for", async () => {
    const other: Connection = { ...conn, bridge: "https://other.local", credential: "cred-2" };
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => Promise.reject(new TypeError("Failed to fetch"))),
    );
    expect(await checkIn(conn, task, "on host one")).toEqual({ status: "queued" });

    const urls: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: unknown) => {
        urls.push(String(url));
        return new Response(JSON.stringify({ message: "ok", task_id: 7, points_earned: 0 }));
      }),
    );
    expect(await pending(other)).toEqual([]);
    expect(await replay(other)).toEqual({ sent: 0, refused: [], remaining: 0 });
    expect(urls).toEqual([]);

    expect(await replay(conn)).toEqual({ sent: 1, refused: [], remaining: 0 });
    expect(urls).toHaveLength(1);
    expect(urls[0]).toContain("https://b.local/");
  });

  it("gives a check-in queued before scopes existed to the first host that reads the queue", async () => {
    await queueStore.put({
      requestId: "app:unscoped",
      taskId: 7,
      taskTitle: "Run 5k",
      notes: "old",
      queuedAt: "2026-12-05T15:00:00.000Z",
      attempts: 0,
    });
    const [adopted] = await pending(conn);
    expect(adopted?.scope).toBe(hostScope(conn));
    expect(await pending({ bridge: "https://other.local" })).toEqual([]);

    const urls: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: unknown) => {
        urls.push(String(url));
        return new Response(JSON.stringify({ message: "ok", task_id: 7, points_earned: 0 }));
      }),
    );
    expect(await replay({ ...conn, bridge: "https://other.local" })).toEqual({
      sent: 0,
      refused: [],
      remaining: 0,
    });
    expect(await replay(conn)).toEqual({ sent: 1, refused: [], remaining: 0 });
    expect(urls).toHaveLength(1);
    expect(urls[0]).toContain("https://b.local/");
  });

  it("adopts each unscoped check-in once, even when two readers adopt at the same time", async () => {
    await queueStore.put({
      requestId: "app:race",
      taskId: 7,
      taskTitle: "Run 5k",
      notes: "",
      queuedAt: "",
      attempts: 0,
    });
    const [first, second] = await Promise.all([pending(conn), pending(conn)]);
    expect(first).toHaveLength(1);
    expect(second).toHaveLength(1);
    await queueStore.delete("app:race");
    await pending(conn);
    expect(await queueStore.all()).toEqual([]);
  });

  it("scopes by bridge and user, not by pairing", async () => {
    expect(hostScope({ bridge: "https://B.local/" })).toBe(hostScope({ bridge: "https://b.local" }));
    expect(hostScope({ bridge: "https://b.local", username: "ana" })).not.toBe(
      hostScope({ bridge: "https://b.local", username: "raj" }),
    );
    expect(hostScope({ bridge: "https://b.local:8766" })).not.toContain(":");
  });

  it("keeps each host's offline copy apart and forgets only one", async () => {
    const one = hostScope(conn);
    const two = hostScope({ bridge: "https://other.local" });
    const offline = () => true;
    const fail = () => Promise.reject(new Error("offline"));
    await cachedRead(one, "tasks", async () => ["one's task"], offline);
    await cachedRead(two, "tasks", async () => ["two's task"], offline);
    await kv.set("cache:tasks", { at: "2026-12-01T00:00:00.000Z", value: ["unscoped"] });
    expect((await cachedRead(two, "tasks", fail, offline)).value).toEqual(["two's task"]);

    vi.stubGlobal(
      "fetch",
      vi.fn(async () => Promise.reject(new TypeError("Failed to fetch"))),
    );
    await checkIn(conn, task, "host one");
    await checkIn({ ...conn, bridge: "https://other.local" }, task, "host two");

    await clearScope(one);
    await expect(cachedRead(one, "tasks", fail, offline)).rejects.toThrow("offline");
    expect(await kv.get("cache:tasks")).toBeUndefined();
    expect((await cachedRead(two, "tasks", fail, offline)).value).toEqual(["two's task"]);
    expect(await pending(conn)).toEqual([]);
    expect((await pending({ bridge: "https://other.local" })).map((i) => i.notes)).toEqual(["host two"]);
  });

  it("keeps the credential in IndexedDB, not web storage", async () => {
    await kv.set("connection", conn);
    expect((await kv.get<Connection>("connection"))?.credential).toBe("cred");
    expect(JSON.stringify({ ...localStorage })).not.toContain("cred");
  });
});
