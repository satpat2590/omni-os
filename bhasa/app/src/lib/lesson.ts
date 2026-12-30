import { callAuthed } from "./api";
import type { HostConnection } from "./storage";

export interface Drill {
  item_id: string;
  kind: string;
  reason: string;
  item: { payload: { written?: string; reading?: string; prompt?: string; translation?: string } };
  drill_preview?: { prompt: string; form_id: string };
}
export interface Attempt {
  item_id: string;
  response: string;
  hint_used: boolean;
  form_id?: string;
}
export interface Submission {
  session_id: string;
  pack_id: string;
  modality: string;
  attempts: Attempt[];
  dharma_task_id?: number;
}
export interface Receipt {
  correct_count: number;
  results: { item_id: string; correct: boolean; expected: string; due_at: string | null }[];
}
export function question(d?: Drill) {
  if (!d) return;
  const p = d.item.payload;
  switch (d.kind) {
    case "vocab":
      return { title: "Give the meaning", text: p.written, hint: p.reading };
    case "cloze":
      return { title: "Fill the gap", text: p.prompt, hint: p.translation };
    case "morphology":
      return { title: "Change the form", text: d.drill_preview?.prompt, hint: p.reading };
  }
}

export async function getLesson(conn: HostConnection, pack: string) {
  // The host ranks all modalities together. Keep due and pinned work ahead of new cards.
  const { queue } = await callAuthed<{ queue: Drill[] }>(
    conn,
    "GET",
    `/api/bhasa/drill?pack=${encodeURIComponent(pack)}&limit=50&max_new=50`,
  );
  return queue.filter((d) => question(d)?.text).slice(0, 5);
}

export function submitLesson(conn: HostConnection, body: Submission) {
  return callAuthed<Receipt>(conn, "POST", "/api/bhasa/sessions", body);
}

// getRandomValues also works on LAN origins without crypto.randomUUID.
export function sessionId() {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return "bhasa:" + Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}
