import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { enqueue, flush, importLocal, learner, localScope, pending } from "./outbox";
import { clearBhasaStorage } from "./storage";

const conn = {
  bridge: "https://host.example",
  connectionId: "first",
  credential: "test",
  name: "one",
  permissions: ["confirm"],
  source: "bhasa" as const,
};
const scope = learner(conn, "1");
const packs = [
  { pack_id: "ja", locale: "ja", version: "1", title: "Japanese", item_count: 1, content_hash: "v1" },
];
const body = {
  session_id: "one",
  pack_id: "ja",
  modality: "practice",
  attempts: [{ item_id: "a", response: "a", hint_used: false }],
};
beforeEach(clearBhasaStorage);
afterEach(() => vi.unstubAllGlobals());
it("holds unpaired work until explicit import and isolates host and learner", async () => {
  await enqueue(localScope, "v1", body);
  await enqueue(localScope, "v1", {
    pack_id: "ja",
    sentence: "水",
    translation: "water",
    source_ref: "test",
  });
  expect(await pending(scope)).toHaveLength(0);
  await importLocal(scope);
  expect(await pending(localScope)).toHaveLength(0);
  expect(await pending(learner({ ...conn, bridge: "https://other.example" }, "1"))).toHaveLength(0);
  expect(await pending(learner(conn, "2"))).toHaveLength(0);
  expect(await pending(scope)).toHaveLength(2);
  const fetcher = vi.fn().mockResolvedValueOnce(Response.json({ owner_id: "2" }));
  vi.stubGlobal("fetch", fetcher);
  await expect(flush(conn, scope, packs)).rejects.toThrow(/Learner/);
  expect(fetcher).toHaveBeenCalledOnce();
});
it("retains work through expiration, stale packs and lost receipts and replays exact IDs", async () => {
  await enqueue(scope, "v1", body);
  await enqueue(scope, "v1", { ...body, session_id: "two" });
  const receipts = new Set<string>();
  let lose = true;
  const fetcher = vi.fn(async (url: string, init: RequestInit) => {
    if (url.includes("/packs")) return Response.json(packs);
    if (url.includes("/diagnostics")) return Response.json({ owner_id: "1" });
    const data = JSON.parse(String(init.body));
    receipts.add(data.session_id);
    if (lose) {
      lose = false;
      throw new Error();
    }
    return Response.json({ session_id: data.session_id });
  });
  vi.stubGlobal("fetch", fetcher);
  fetcher.mockResolvedValueOnce(new Response("", { status: 401 }));
  await expect(flush(conn, scope, packs)).rejects.toThrow();
  await expect(flush(conn, scope, [])).rejects.toThrow(/Pack changed/);
  expect(receipts.size).toBe(0);
  await expect(flush(conn, scope, packs)).rejects.toThrow();
  expect(await pending(scope)).toHaveLength(2);
  expect(await flush({ ...conn, connectionId: "second" }, scope, packs)).toBe(2);
  expect(receipts.size).toBe(2);
  expect(await pending(scope)).toHaveLength(0);
});
it("will not overwrite a queued session from a second tab", async () => {
  await enqueue(scope, "v1", body);
  await enqueue(scope, "v1", body);
  await expect(enqueue(scope, "v1", { ...body, attempts: [] })).rejects.toBeTruthy();
  expect((await pending(scope))[0]?.payload).toEqual(body);
});
it("refreshes after partial success and retains stale content", async () => {
  await enqueue(scope, "v1", body);
  await enqueue(scope, "old", { ...body, session_id: "other" });
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) =>
      Response.json(
        url.includes("diagnostics")
          ? { owner_id: "1" }
          : url.includes("packs")
            ? packs
            : { session_id: "one" },
      ),
    ),
  );
  expect(await flush(conn, scope, packs)).toBe(1);
  expect((await pending(scope)).map((r) => r.id)).toEqual(["other"]);
});
