import { type BhasaPackSummary, bhasaApi, callAuthed } from "./api";
import { type Submission, sessionId } from "./lesson";
import { bhasaKv, type HostConnection, moveEntry } from "./storage";

export const localScope = "standalone";
export function learner(conn: HostConnection, owner: string) {
  return JSON.stringify([conn.bridge, String(owner), conn.username ?? ""]);
}
interface Note {
  pack_id: string;
  sentence: string;
  reading?: string;
  translation: string;
  source_ref: string;
  target_item_id?: string;
}
export interface Write {
  id: string;
  created: number;
  hash: string;
  payload: Submission | Note;
}
function prefix(scope: string) {
  return `pending:${scope}:`;
}
export async function enqueue(scope: string, hash: string, payload: Write["payload"]) {
  const id = "session_id" in payload ? payload.session_id : sessionId();
  const row = { id, created: Date.now(), hash, payload };
  const key = prefix(scope) + id;
  try {
    await bhasaKv.add(key, row);
  } catch (e) {
    const previous = await bhasaKv.get<Write>(key);
    if (!previous || previous.hash !== hash || JSON.stringify(previous.payload) !== JSON.stringify(payload))
      throw new Error("Cannot replace pending work.", { cause: e });
    return previous;
  }
  return row;
}
export async function pending(scope: string) {
  const keys = (await bhasaKv.keys()).filter(
    (k): k is string => typeof k === "string" && k.startsWith(prefix(scope)),
  );
  const rows = await Promise.all(keys.map((k) => bhasaKv.get<Write>(k)));
  return rows.filter((r): r is Write => !!r).sort((a, b) => a.created - b.created);
}
export async function importLocal(scope: string) {
  if (scope === localScope) return;
  for (const row of await pending(localScope)) {
    await moveEntry(prefix(localScope) + row.id, prefix(scope) + row.id);
  }
}
export async function flush(conn: HostConnection, scope: string, packs: BhasaPackSummary[]) {
  const sync = () => replay(conn, scope, packs);
  if (navigator.locks) return navigator.locks.request("bhasa-sync", sync);
  return sync();
}
async function replay(conn: HostConnection, scope: string, packs: BhasaPackSummary[]) {
  const rows = await pending(scope);
  if (!rows.length || scope === localScope) return 0;
  const profile = await bhasaApi.getDiagnostics(conn);
  if (learner(conn, profile.owner_id) !== scope) throw new Error("Learner changed. Sign in again to sync.");
  const current = await bhasaApi.listPacks(conn);
  let count = 0;
  const failures = new Set<string>();
  for (const row of rows) {
    const body = row.payload;
    if (
      ![packs, current].every((list) =>
        list.some((p) => p.pack_id === body.pack_id && p.content_hash === row.hash),
      )
    ) {
      failures.add("Pack changed. Saved work is held for the matching version.");
      continue;
    }
    try {
      if ("session_id" in body) {
        const receipt = await callAuthed<{ session_id: string }>(conn, "POST", "/api/bhasa/sessions", body);
        if (receipt.session_id !== body.session_id) throw new Error("Receipt mismatch");
      } else {
        const saved = await callAuthed<{ sentence: string }>(
          conn,
          "POST",
          "/api/bhasa/mined-sentences",
          body,
        );
        if (saved.sentence !== body.sentence) throw new Error("Sentence mismatch");
      }
      await bhasaKv.delete(prefix(scope) + row.id);
      count++;
    } catch {
      failures.add("Sync failed. Check your connection and permissions, then retry.");
      break;
    }
  }
  if (failures.size && !count) throw new Error([...failures].join(" "));
  return count;
}
