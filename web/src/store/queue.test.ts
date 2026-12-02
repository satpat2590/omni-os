import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Connection } from "../api/client";
import { clearAll, kv } from "./db";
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
    expect(await pending()).toEqual([]);
  });

  it("queues offline and replays with the same request id", async () => {
    const down = vi.fn(async () => {
      throw new TypeError("offline");
    });
    vi.stubGlobal("fetch", down);
    expect(await checkIn(conn, task, "felt good")).toEqual({ status: "queued" });
    const [queued] = await pending();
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
    expect(await pending()).toEqual([]);
  });

  it("keeps a check-in the bridge failed on, and drops one it refused", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({ error: "busy" }), { status: 503 })),
    );
    expect(await checkIn(conn, task, "")).toEqual({ status: "queued" });
    expect(await replay(conn)).toEqual({ sent: 0, refused: [], remaining: 1 });
    expect((await pending())[0]?.attempts).toBe(2);

    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({ error: "This task is archived" }), { status: 409 })),
    );
    const result = await replay(conn);
    expect(result.sent).toBe(0);
    expect(result.refused[0]?.error).toBe("This task is archived");
    expect(await pending()).toEqual([]);
  });

  it("refuses at once, without queueing, what the bridge will never accept", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({ error: "Not permitted" }), { status: 403 })),
    );
    await expect(checkIn(conn, task, "")).rejects.toThrow("Not permitted");
    expect(await pending()).toEqual([]);
  });

  it("keeps the credential in IndexedDB, not web storage", async () => {
    await kv.set("connection", conn);
    expect((await kv.get<Connection>("connection"))?.credential).toBe("cred");
    expect(JSON.stringify({ ...localStorage })).not.toContain("cred");
  });
});
