import type { BhasaErrorProfile, BhasaPackSummary } from "./api";
import { type Drill, normalizeAnswer, type Submission } from "./lesson";
import type { FsrsModalitySummary, LanguageBundle, PackItem } from "./roadmap";
import { bhasaKv, type HostConnection } from "./storage";
import { type Point, validateGuidedStroke } from "./strokes";

interface MinedSentence {
  id?: number | string;
  pack_id: string;
  sentence: string;
  reading?: string;
  translation: string;
  source_item_id?: string;
  notes?: string;
  created_at?: string;
}

export interface LocalCheckpointRecord {
  passed: boolean;
  score: number;
  completedAt: string;
}

export interface LocalCheckpointQuestion {
  position: number;
  item_id: string;
  prompt: string;
  instruction: string;
  choices: string[];
  answer: string;
  why: string;
}

const FSRS_KEY = "local:fsrs";
const SENTENCES_KEY = "local:sentences";
const PENDING_SESSIONS_KEY = "local:pending_sessions";
const CHECKPOINTS_KEY = "local:checkpoints";

type LocalFsrsMap = Record<string, Record<string, FsrsModalitySummary>>;

function bundledPacks(): LanguageBundle[] {
  return typeof __BUNDLED_PACKS__ !== "undefined" && Array.isArray(__BUNDLED_PACKS__)
    ? (__BUNDLED_PACKS__ as LanguageBundle[])
    : [];
}

function findPack(packId: string): LanguageBundle | undefined {
  return bundledPacks().find((p) => p.pack_id === packId);
}

async function readFsrs(): Promise<LocalFsrsMap> {
  return (await bhasaKv.get<LocalFsrsMap>(FSRS_KEY)) ?? {};
}

async function writeFsrs(data: LocalFsrsMap): Promise<void> {
  await bhasaKv.set(FSRS_KEY, data);
}

function updateFsrsCard(
  prev: FsrsModalitySummary | undefined,
  modality: string,
  correct: boolean,
  now: Date,
): FsrsModalitySummary {
  const prevReps = prev?.reps ?? 0;
  const prevLapses = prev?.lapses ?? 0;
  const prevStability = prev?.stability ?? 0;
  const prevDiff = prev?.difficulty ?? 5.0;

  let stability: number;
  let difficulty: number;
  let state: string;
  let reps: number;
  let lapses: number;
  let intervalDays: number;

  if (correct) {
    reps = prevReps + 1;
    lapses = prevLapses;
    difficulty = Math.max(1.0, prevDiff - 0.15);
    stability = prevStability <= 0 ? 1.5 : Number((prevStability * (reps === 1 ? 2.0 : 2.3)).toFixed(2));
    state = stability >= 7 ? "review" : "learning";
    intervalDays = Math.max(1, Math.round(stability));
  } else {
    reps = prevReps + 1;
    lapses = prevLapses + 1;
    difficulty = Math.min(10.0, prevDiff + 0.5);
    stability = 0.5;
    state = "relearning";
    intervalDays = 0.25;
  }

  const dueAt = new Date(now.getTime() + intervalDays * 24 * 60 * 60 * 1000).toISOString();
  return {
    modality,
    state,
    reps,
    lapses,
    stability,
    difficulty,
    due_at: dueAt,
  };
}

export function buildAnnotatedPassage(
  item: PackItem,
  packItems: PackItem[],
  knownIds: string[],
): PackItem["annotated"] | undefined {
  const known = new Set(knownIds);
  const authored = item.payload.tokens ?? item.annotated?.tokens;
  if (authored) {
    const tokens = authored.map((t) => {
      const learned = !!t.item_id && known.has(t.item_id);
      return { ...t, known: learned, show_gloss: !learned };
    });
    return {
      ...item.payload,
      title: item.payload.title ?? item.annotated?.title ?? item.item_id,
      translation: item.payload.translation ?? item.annotated?.translation ?? "",
      tokens,
      known_token_ratio: tokens.length
        ? Number((tokens.filter((t) => t.known).length / tokens.length).toFixed(3))
        : 0,
    };
  }
  const text = item.payload.text ?? "";
  if (!text) return undefined;

  const vocabBySurface = new Map<string, PackItem>();
  for (const candidate of packItems) {
    if (candidate.kind === "vocab" && candidate.payload.written) {
      vocabBySurface.set(candidate.payload.written, candidate);
    }
  }

  const rawTokens = text.includes(" ")
    ? text.split(/(\s+)/).filter((t) => t.trim().length > 0)
    : Array.from(text);

  const tokens = rawTokens.map((surface) => {
    const clean = surface.replace(/[。、！？.,!?;:।]/g, "");
    const vocab = vocabBySurface.get(surface) ?? vocabBySurface.get(clean);
    return {
      surface,
      reading: vocab?.payload.reading ?? "",
      gloss: vocab?.payload.meaning ?? "",
      item_id: vocab?.item_id,
      show_gloss: !vocab || !known.has(vocab.item_id),
    };
  });

  return {
    title: item.payload.title ?? item.item_id,
    translation: item.payload.translation ?? "",
    known_token_ratio: tokens.length ? tokens.filter((t) => !t.show_gloss).length / tokens.length : 0,
    tokens,
  };
}

function packSummaryMapForFsrs(packFsrs: Record<string, FsrsModalitySummary>): {
  fsrs_summary: Record<string, FsrsModalitySummary[]>;
  known_item_ids: string[];
  learned_item_ids: string[];
} {
  const fsrs_summary: Record<string, FsrsModalitySummary[]> = {};
  const known = new Set<string>();
  const learned = new Set<string>();

  for (const [key, summary] of Object.entries(packFsrs)) {
    const [itemId] = key.split("::");
    if (!itemId) continue;
    if (!fsrs_summary[itemId]) fsrs_summary[itemId] = [];
    fsrs_summary[itemId].push(summary);
    if (summary.reps > 0 && summary.lapses === 0) learned.add(itemId);
    else if (summary.reps > 0 && summary.stability >= 1) learned.add(itemId);
    if (summary.stability >= 7) known.add(itemId);
  }

  return {
    fsrs_summary,
    known_item_ids: Array.from(known),
    learned_item_ids: Array.from(learned),
  };
}

export function listLocalPackSummaries(): BhasaPackSummary[] {
  return bundledPacks().map((p) => ({
    pack_id: p.pack_id,
    locale: p.locale,
    version: p.version,
    title: p.title,
    content_hash: p.content_hash,
    item_count: p.items.length,
  }));
}

export async function getLocalDiagnostics(packFilter?: string): Promise<BhasaErrorProfile> {
  const fsrs = await readFsrs();
  const nowMs = Date.now();
  const knownAll = new Set<string>();
  const learnedAll = new Set<string>();
  let dueCount = 0;
  const hints: BhasaErrorProfile["exam_readiness_hint"] = [];

  for (const pack of bundledPacks()) {
    if (packFilter && pack.pack_id !== packFilter) continue;
    const packFsrs = fsrs[pack.pack_id] ?? {};
    const { known_item_ids, learned_item_ids } = packSummaryMapForFsrs(packFsrs);
    for (const id of known_item_ids) knownAll.add(id);
    for (const id of learned_item_ids) learnedAll.add(id);
    for (const entry of Object.values(packFsrs)) {
      if (entry.due_at && new Date(entry.due_at).getTime() <= nowMs) {
        dueCount += 1;
      }
    }

    const levels = pack.manifest?.levels ?? [];
    for (const level of levels) {
      const levelItems = pack.items.filter((i) => i.level === level);
      const total = levelItems.length;
      const stable = levelItems.filter((i) => known_item_ids.includes(i.item_id)).length;
      const learned = levelItems.filter((i) => learned_item_ids.includes(i.item_id)).length;
      const pct = total ? Math.round((100 * learned) / total) : 0;
      hints.push({
        pack_id: pack.pack_id,
        level,
        total_items: total,
        stable_items: stable,
        learned_items: learned,
        readiness_pct: pct,
        ready_for_atma_exam: total > 0 && stable >= Math.ceil(total * 0.8),
        note: "Local progress · Connect Omni to sync with your Atma Soul Tree.",
      });
    }
  }

  return {
    owner_id: "local",
    pack_id: packFilter ?? null,
    known_item_ids: Array.from(knownAll),
    learned_item_ids: Array.from(learnedAll),
    due_count: dueCount,
    exam_readiness_hint: hints,
  };
}

export async function getPendingLocalSessionCount(): Promise<number> {
  const list = (await bhasaKv.get<Submission[]>(PENDING_SESSIONS_KEY)) ?? [];
  return list.length;
}

export async function syncLocalSessionsToOmni(
  conn: HostConnection,
  submitFn: (conn: HostConnection, method: string, path: string, body?: unknown) => Promise<unknown>,
): Promise<{ synced: number; failed: number }> {
  const list = (await bhasaKv.get<Submission[]>(PENDING_SESSIONS_KEY)) ?? [];
  if (!list.length) return { synced: 0, failed: 0 };

  const remaining: Submission[] = [];
  let synced = 0;
  let failed = 0;
  for (const sub of list) {
    try {
      await submitFn(conn, "POST", "/api/bhasa/sessions", sub);
      synced += 1;
    } catch {
      remaining.push(sub);
      failed += 1;
    }
  }
  await bhasaKv.set(PENDING_SESSIONS_KEY, remaining);
  return { synced, failed };
}

export async function getLocalCheckpoints(): Promise<Record<string, LocalCheckpointRecord>> {
  return (await bhasaKv.get<Record<string, LocalCheckpointRecord>>(CHECKPOINTS_KEY)) ?? {};
}

export async function recordLocalCheckpointResult(
  key: string,
  passed: boolean,
  score: number,
): Promise<void> {
  const existing = await getLocalCheckpoints();
  existing[key] = { passed, score, completedAt: new Date().toISOString() };
  await bhasaKv.set(CHECKPOINTS_KEY, existing);
}

export function buildLocalCheckpointQuiz(
  packId: string,
  scope: { unitId?: string; level?: string },
): LocalCheckpointQuestion[] {
  const pack = findPack(packId);
  if (!pack) return [];

  let candidates = pack.items;
  if (scope.unitId) {
    const unit = pack.manifest?.roadmap?.flatMap((s) => s.units).find((u) => u.unit_id === scope.unitId);
    if (unit?.item_ids.length) {
      const set = new Set(unit.item_ids);
      candidates = pack.items.filter((i) => set.has(i.item_id));
    }
  } else if (scope.level) {
    candidates = pack.items.filter((i) => i.level === scope.level);
  }

  const quizzable = candidates.filter((i) => {
    const hasScript = i.kind === "script" && i.payload.glyph && i.payload.accepted?.length;
    const hasVocab = i.kind === "vocab" && i.payload.written && i.payload.accepted?.length;
    const hasAudio = i.kind === "audio" && i.payload.text && i.payload.translation;
    return Boolean(hasScript || hasVocab || hasAudio);
  });

  const pool = quizzable.length ? quizzable : candidates.filter((i) => i.payload.accepted?.length);
  const allDistractors = pack.items
    .map((i) => i.payload.meaning ?? i.payload.reading ?? i.payload.translation ?? i.payload.accepted?.[0])
    .filter((v): v is string => Boolean(v));

  return pool.slice(0, 5).map((item, pos) => {
    const answer =
      item.payload.meaning ??
      item.payload.reading ??
      item.payload.translation ??
      item.payload.accepted?.[0] ??
      "";
    const prompt = item.payload.glyph ?? item.payload.written ?? item.payload.text ?? item.item_id;
    const instruction =
      item.kind === "script"
        ? "Choose the correct reading"
        : item.kind === "audio"
          ? "Choose the matching meaning"
          : "Choose the correct meaning";
    const distractors = allDistractors
      .filter((d) => normalizeAnswer(d) !== normalizeAnswer(answer))
      .slice(pos * 2, pos * 2 + 3);
    const choices = Array.from(new Set([answer, ...distractors])).sort((a, b) => a.localeCompare(b));
    return {
      position: pos,
      item_id: item.item_id,
      prompt,
      instruction,
      choices,
      answer,
      why: item.payload.reading ? `${prompt} (${item.payload.reading}) — ${answer}` : `${prompt} — ${answer}`,
    };
  });
}

function resolveItemAccepted(item: PackItem, formId?: string): { accepted: string[]; expected: string } {
  if (item.kind === "passage" && formId !== undefined) {
    const payload = item.payload as {
      questions?: { prompt?: string; accepted?: string[] }[];
    };
    const qi = Number(formId);
    const qAccepted = payload.questions?.[qi]?.accepted ?? [];
    return { accepted: qAccepted, expected: qAccepted[0] ?? "" };
  }
  if (item.kind === "morphology" && formId) {
    const payload = item.payload as {
      forms?: { form_id: string; accepted?: string[] }[];
      accepted?: string[];
    };
    const form = payload.forms?.find((f) => f.form_id === formId);
    const acc = form?.accepted ?? payload.accepted ?? [];
    return { accepted: acc, expected: acc[0] ?? "" };
  }
  const acc = item.payload.accepted ?? [];
  return { accepted: acc, expected: acc[0] ?? item.payload.translation ?? item.payload.meaning ?? "" };
}

export async function handleLocalBhasaRequest<T>(method: string, path: string, body?: unknown): Promise<T> {
  const url = new URL(path, "https://local.bhasa");
  const pathname = url.pathname;

  if (method === "GET" && pathname === "/api/bhasa/packs") {
    return listLocalPackSummaries() as T;
  }

  if (method === "GET" && pathname.startsWith("/api/bhasa/packs/")) {
    const packId = decodeURIComponent(pathname.slice("/api/bhasa/packs/".length));
    const pack = findPack(packId);
    if (!pack) throw new Error(`Language pack "${packId}" not found locally.`);
    const fsrs = await readFsrs();
    const packFsrs = fsrs[packId] ?? {};
    const { fsrs_summary, known_item_ids, learned_item_ids } = packSummaryMapForFsrs(packFsrs);
    const includeAnnotated = url.searchParams.get("include_annotated") === "true";
    const items = includeAnnotated
      ? pack.items.map((item) =>
          item.kind === "passage"
            ? { ...item, annotated: buildAnnotatedPassage(item, pack.items, known_item_ids) }
            : item,
        )
      : pack.items;
    return {
      ...pack,
      items,
      known_item_ids,
      learned_item_ids,
      fsrs_summary,
    } as T;
  }

  if (method === "GET" && pathname === "/api/bhasa/drill") {
    const packId = url.searchParams.get("pack") ?? "ja";
    const modality = url.searchParams.get("modality") ?? "practice";
    const level = url.searchParams.get("level");
    const limit = Number(url.searchParams.get("limit") ?? "20");
    const pack = findPack(packId);
    if (!pack) return { queue: [] } as T;

    const fsrs = await readFsrs();
    const packFsrs = fsrs[packId] ?? {};
    const nowMs = Date.now();
    const practiceKinds = new Set(["vocab", "cloze", "morphology", "script", "radical"]);

    const candidates = pack.items.filter((item) => {
      if (level && item.level !== level) return false;
      if (modality === "practice") return practiceKinds.has(item.kind);
      return true;
    });

    const queue: Drill[] = [];
    for (const item of candidates) {
      const card = packFsrs[`${item.item_id}::${modality}`];
      const isDue = Boolean(card?.due_at && new Date(card.due_at).getTime() <= nowMs);
      const isNew = !card;
      if (!isDue && !isNew) continue;

      let drillPreview: Drill["drill_preview"];
      if (item.kind === "morphology") {
        const forms = (item.payload as { forms?: { form_id: string; prompt: string }[] }).forms;
        const firstForm = forms?.[0];
        if (firstForm) {
          drillPreview = { form_id: firstForm.form_id, prompt: firstForm.prompt };
        }
      }
      queue.push({
        item_id: item.item_id,
        kind: item.kind,
        reason: isDue ? "due" : "new",
        item: { payload: item.payload },
        drill_preview: drillPreview,
      });
    }

    queue.sort((a, b) => (a.reason === "due" && b.reason !== "due" ? -1 : a.reason === b.reason ? 0 : 1));
    return { queue: queue.slice(0, Math.max(1, limit)) } as T;
  }

  if (method === "POST" && pathname === "/api/bhasa/sessions") {
    const sub = body as {
      session_id: string;
      pack_id: string;
      modality: string;
      dharma_task_id?: number;
      attempts: Array<{
        item_id: string;
        response?: string;
        form_id?: string;
        hint_used?: boolean;
        user_strokes?: Point[][];
      }>;
    };
    const pack = findPack(sub.pack_id);
    const fsrs = await readFsrs();
    const packFsrs = fsrs[sub.pack_id] ?? {};
    fsrs[sub.pack_id] = packFsrs;
    const now = new Date();
    let correctCount = 0;

    const results = (sub.attempts ?? []).map((att) => {
      const item = pack?.items.find((i) => i.item_id === att.item_id);
      const cardKey = `${att.item_id}::${sub.modality || "practice"}`;

      if (sub.modality === "writing" && item?.payload.strokes) {
        const expectedPaths = item.payload.strokes;
        const userStrokes = att.user_strokes ?? [];
        let matched = 0;
        for (let i = 0; i < Math.min(expectedPaths.length, userStrokes.length); i++) {
          const check = validateGuidedStroke(userStrokes[i] ?? [], expectedPaths[i] ?? "");
          if (check.valid) matched += 1;
        }
        const score = expectedPaths.length
          ? Math.round((100 * matched) / Math.max(expectedPaths.length, userStrokes.length))
          : 100;
        const correct = score >= 70 && userStrokes.length === expectedPaths.length;
        if (correct) correctCount += 1;
        const updated = updateFsrsCard(packFsrs[cardKey], "writing", correct, now);
        packFsrs[cardKey] = updated;
        return {
          item_id: att.item_id,
          correct,
          expected: item.payload.glyph ?? "",
          due_at: updated.due_at,
          stroke_evaluation: {
            correct,
            score,
            feedback: correct
              ? "Good stroke order and shape."
              : `Matched ${matched} of ${expectedPaths.length} strokes.`,
          },
        };
      }

      const { accepted, expected } = item
        ? resolveItemAccepted(item, att.form_id)
        : { accepted: [], expected: "" };
      const respNorm = normalizeAnswer(att.response ?? "");
      const correct =
        accepted.length > 0 ? accepted.some((a) => normalizeAnswer(a) === respNorm) : respNorm.length > 0;
      if (correct) correctCount += 1;
      const updated = updateFsrsCard(packFsrs[cardKey], sub.modality || "practice", correct, now);
      packFsrs[cardKey] = updated;
      return {
        item_id: att.item_id,
        correct,
        expected,
        due_at: updated.due_at,
      };
    });

    await writeFsrs(fsrs);
    const pending = (await bhasaKv.get<Submission[]>(PENDING_SESSIONS_KEY)) ?? [];
    if (sub.modality !== "writing") {
      pending.push({
        session_id: sub.session_id,
        pack_id: sub.pack_id,
        modality: sub.modality,
        dharma_task_id: sub.dharma_task_id,
        attempts: sub.attempts.map((a) => ({
          item_id: a.item_id,
          response: a.response ?? "",
          hint_used: Boolean(a.hint_used),
          form_id: a.form_id,
        })),
      });
      await bhasaKv.set(PENDING_SESSIONS_KEY, pending);
    }
    return { correct_count: correctCount, results } as T;
  }

  if (
    method === "GET" &&
    (pathname === "/api/bhasa/mined-sentences" || pathname === "/api/bhasa/sentences")
  ) {
    const packId = url.searchParams.get("pack") ?? "";
    const all = (await bhasaKv.get<Record<string, MinedSentence[]>>(SENTENCES_KEY)) ?? {};
    return { items: packId ? (all[packId] ?? []) : Object.values(all).flat() } as T;
  }

  if (
    method === "POST" &&
    (pathname === "/api/bhasa/mined-sentences" || pathname === "/api/bhasa/sentences")
  ) {
    const payload = body as MinedSentence;
    const all = (await bhasaKv.get<Record<string, MinedSentence[]>>(SENTENCES_KEY)) ?? {};
    const list = all[payload.pack_id] ?? [];
    const saved: MinedSentence = {
      ...payload,
      id: payload.id ?? `local:${Date.now()}`,
      created_at: new Date().toISOString(),
    };
    all[payload.pack_id] = [saved, ...list.filter((r) => r.sentence !== saved.sentence)];
    await bhasaKv.set(SENTENCES_KEY, all);
    return saved as T;
  }

  if (method === "GET" && pathname === "/api/bhasa/diagnostics") {
    const packId = url.searchParams.get("pack") ?? undefined;
    return (await getLocalDiagnostics(packId)) as T;
  }

  return {} as T;
}
