import { callAuthed } from "./api";
import type { HostConnection } from "./storage";

/** A form as the offline bundle carries it; the host's pack lists form ids only. */
export interface GrammarForm {
  form_id: string;
  prompt: string;
  accepted: string[];
}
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
      lemma?: string;
      forms?: (string | GrammarForm)[];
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

const DRILL_CAP = 50;

interface PackCards {
  manifest?: {
    morphology_rules?: Record<string, { forms?: Record<string, { label?: string }> }>;
  };
  items: {
    item_id: string;
    kind: string;
    payload: Drill["item"]["payload"] & { paradigm?: string };
  }[];
  fsrs_summary?: Record<string, { modality: string; state: string; due_at: string | null }[]>;
}

/** Build a drill card from the pack itself, for unit items the capped drill queue did not return. */
function packCard(pack: PackCards, item: PackCards["items"][number], reason: string): Drill {
  const p = item.payload;
  const card: Drill = { item_id: item.item_id, kind: item.kind, reason, item: { payload: p } };
  const form = p.forms?.[0];
  const rules = pack.manifest?.morphology_rules?.[p.paradigm ?? ""];
  // The offline bundle carries finished forms; the host's pack needs its rules for the label.
  if (item.kind === "morphology" && typeof form === "object") {
    card.drill_preview = { form_id: form.form_id, prompt: form.prompt };
  } else if (item.kind === "morphology" && typeof form === "string" && rules) {
    const label = rules.forms?.[form]?.label ?? form;
    card.drill_preview = { form_id: form, prompt: `${p.lemma} (${p.meaning ?? ""}) -> ${label}` };
  }
  return card;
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
    `/api/bhasa/drill?pack=${encodeURIComponent(pack)}&modality=practice${levelQuery}&limit=${DRILL_CAP}&max_new=${DRILL_CAP}`,
  );
  const unitIds = options?.itemIds?.length ? options.itemIds : null;
  const allowed = unitIds ? new Set(unitIds) : null;
  const limit = options?.limit ?? (allowed ? 8 : 5);
  const playable = queue.filter((d) => (!allowed || allowed.has(d.item_id)) && Boolean(question(d)?.text));
  // The drill is capped across the whole pack, so a unit far down the roadmap can fall outside it.
  const capped = queue.length >= DRILL_CAP;
  if (!unitIds || !allowed || (!capped && (playable.length || !options?.practiceAgain))) {
    return playable.slice(0, limit);
  }
  const bundle = await callAuthed<PackCards>(conn, "GET", `/api/bhasa/packs/${encodeURIComponent(pack)}`);
  const unit = bundle.items
    .filter((i) => allowed.has(i.item_id))
    .sort((a, b) => unitIds.indexOf(a.item_id) - unitIds.indexOf(b.item_id));
  if (capped) {
    const queued = new Set(queue.map((d) => d.item_id));
    for (const item of unit) {
      if (queued.has(item.item_id)) continue;
      const row = bundle.fsrs_summary?.[item.item_id]?.find((r) => r.modality === "practice");
      const isNew = !row || row.state === "new";
      if (!isNew && !(row.due_at && Date.parse(row.due_at) <= Date.now())) continue;
      const card = packCard(bundle, item, isNew ? "new" : "due");
      if (question(card)?.text) playable.push(card);
    }
  }
  if (playable.length || !options?.practiceAgain) return playable.slice(0, limit);
  // Only re-serve future-scheduled unit cards when the learner explicitly chooses to practice again.
  return unit
    .map((i) => packCard(bundle, i, "unit review"))
    .filter((d) => Boolean(question(d)?.text))
    .slice(0, limit);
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
  const form = card.item.payload.forms?.find(
    (f): f is GrammarForm => typeof f !== "string" && f.form_id === card.drill_preview?.form_id,
  );
  const accepted = (form ?? card.item.payload).accepted?.filter((a) => a.trim().length > 0) ?? [];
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
