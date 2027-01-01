import { callAuthed } from "./api";
import type { HostConnection } from "./storage";

export interface Drill {
  item_id: string;
  kind: string;
  reason: string;
  item: {
    payload: {
      written?: string;
      reading?: string;
      phonetic_hint?: string;
      example?: string;
      prompt?: string;
      translation?: string;
      glyph?: string;
      meaning?: string;
      accepted?: string[];
      strokes?: string[];
    };
  };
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
    case "script":
      if (!p.glyph || !p.accepted?.length) return;
      return {
        title: "Give the reading",
        text: p.glyph,
        hint: p.phonetic_hint || p.example || "Type the Romanized reading (e.g. a, ka, shi).",
      };
    case "radical":
      if (!p.glyph || !p.accepted?.length) return;
      return { title: "Name the radical meaning", text: p.glyph, hint: undefined };
  }
}

export async function getLesson(
  conn: HostConnection,
  pack: string,
  options?: { itemIds?: string[]; level?: string; limit?: number; practiceAgain?: boolean },
) {
  // Scope lesson drills to modality=practice so writing FSRS rows never hide reading/recall cards.
  const levelQuery = options?.level ? `&level=${encodeURIComponent(options.level)}` : "";
  const { queue } = await callAuthed<{ queue: Drill[] }>(
    conn,
    "GET",
    `/api/bhasa/drill?pack=${encodeURIComponent(pack)}&modality=practice${levelQuery}&limit=50&max_new=50`,
  );
  const allowed = options?.itemIds?.length ? new Set(options.itemIds) : null;
  const playable = queue.filter((d) => (!allowed || allowed.has(d.item_id)) && Boolean(question(d)?.text));
  if (playable.length || !allowed || !options?.practiceAgain) {
    return playable.slice(0, options?.limit ?? (allowed ? 8 : 5));
  }
  // Only re-serve future-scheduled unit cards when the learner explicitly chooses to practice again.
  const bundle = await callAuthed<{
    items: { item_id: string; kind: string; payload: Drill["item"]["payload"] }[];
  }>(conn, "GET", `/api/bhasa/packs/${encodeURIComponent(pack)}`);
  return bundle.items
    .filter((i) => allowed.has(i.item_id))
    .map(
      (i): Drill => ({
        item_id: i.item_id,
        kind: i.kind,
        reason: "unit review",
        item: { payload: i.payload },
      }),
    )
    .filter((d) => Boolean(question(d)?.text))
    .slice(0, options?.limit ?? 8);
}

export function submitLesson(conn: HostConnection, body: Submission) {
  return callAuthed<Receipt>(conn, "POST", "/api/bhasa/sessions", body);
}

// getRandomValues also works on LAN origins without crypto.randomUUID.
export function sessionId() {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return `bhasa:${Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("")}`;
}

export function normalizeAnswer(value: string): string {
  return value
    .normalize("NFKC")
    .toLowerCase()
    .replace(/[.,!?;:'"()[\]{}\-_/\\…\u3000-\u303f\uff01-\uff0f\uff1a-\uff20\u0964\u0965]/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

export interface LocalCardCheck {
  verifiable: boolean;
  correct: boolean;
  expected: string;
}

export function checkCardLocally(card: Drill, response: string): LocalCardCheck {
  const accepted = card.item.payload.accepted?.filter((a) => a.trim().length > 0) ?? [];
  if (!accepted.length) {
    return { verifiable: false, correct: true, expected: "" };
  }
  const normalized = normalizeAnswer(response);
  const correct = normalized.length > 0 && accepted.some((a) => normalizeAnswer(a) === normalized);
  return {
    verifiable: true,
    correct,
    expected: accepted[0] ?? "",
  };
}
