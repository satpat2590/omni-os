export interface LanguageCatalogEntry {
  name: string;
  nativeName: string;
  tagline: string;
  keywords: string[];
}

export const LANGUAGE_CATALOG: Record<string, LanguageCatalogEntry> = {
  ja: {
    name: "Japanese",
    nativeName: "日本語",
    tagline: "Hiragana, Katakana & Kanji · Everyday grammar, graded stories & pitch accent",
    keywords: ["japanese", "日本語", "nihongo", "hiragana", "katakana", "kanji", "kana"],
  },
  hi: {
    name: "Hindi",
    nativeName: "हिन्दी",
    tagline: "Devanagari script · Everyday conversation, postpositions & graded stories",
    keywords: ["hindi", "हिन्दी", "हिंदी", "devanagari"],
  },
  es: {
    name: "Spanish",
    nativeName: "Español",
    tagline: "Core verb inflections, everyday conversation, graded stories & pronunciation",
    keywords: ["spanish", "español", "espanol"],
  },
  ko: {
    name: "Korean",
    nativeName: "한국어",
    tagline: "Hangul syllable blocks, politeness levels, particles & spoken rhythm",
    keywords: ["korean", "한국어", "hangul"],
  },
  zh: {
    name: "Mandarin Chinese",
    nativeName: "中文",
    tagline: "Character strokes & radicals, tone contours, sentence patterns & reading",
    keywords: ["chinese", "mandarin", "中文", "汉语", "hanzi"],
  },
  fr: {
    name: "French",
    nativeName: "Français",
    tagline: "Core grammar & verb forms, graded reading & spoken phrasing",
    keywords: ["french", "français", "francais"],
  },
  de: {
    name: "German",
    nativeName: "Deutsch",
    tagline: "Cases, verb placement, compound vocabulary & graded reading",
    keywords: ["german", "deutsch"],
  },
  ar: {
    name: "Arabic",
    nativeName: "العربية",
    tagline: "Connected script forms, root patterns, everyday vocabulary & listening",
    keywords: ["arabic", "العربية"],
  },
  sa: {
    name: "Sanskrit",
    nativeName: "संस्कृतम्",
    tagline: "Devanagari phonetics, sandhi, declensions & classical passages",
    keywords: ["sanskrit", "संस्कृतम्", "संस्कृत"],
  },
  pt: {
    name: "Portuguese",
    nativeName: "Português",
    tagline: "Core conjugations, everyday idioms, graded stories & listening",
    keywords: ["portuguese", "português", "portugues"],
  },
};

export interface ManifestLanguage {
  name?: string;
  native_name?: string;
  tagline?: string;
}

export interface ManifestRoadmapUnit {
  unit_id: string;
  title: string;
  summary?: string;
  item_ids: string[];
}

export interface ManifestRoadmapStage {
  stage_id: string;
  level: string;
  title: string;
  summary?: string;
  units: ManifestRoadmapUnit[];
}

export interface PackManifest {
  levels?: string[];
  scripts?: string[];
  description?: string;
  language?: ManifestLanguage;
  roadmap?: ManifestRoadmapStage[];
  lessons?: {
    lesson_id: string;
    title: string;
    kind: "lesson" | "review";
    level: string;
    description?: string;
    item_ids: string[];
  }[];
}

export interface PackItem {
  item_id: string;
  kind: "script" | "radical" | "vocab" | "morphology" | "cloze" | "passage" | "audio";
  level: string;
  soul_tree_node?: string | null;
  asset_url?: string;
  annotated?: {
    title: string;
    translation: string;
    known_token_ratio?: number;
    tokens: { surface: string; reading: string; gloss: string; item_id?: string; show_gloss: boolean }[];
  };
  payload: {
    glyph?: string;
    meaning?: string;
    written?: string;
    lemma?: string;
    reading?: string;
    prompt?: string;
    translation?: string;
    title?: string;
    tokens?: { surface: string; reading: string; gloss: string; item_id?: string }[];
    questions?: { prompt: string; accepted: string[] }[];
    text?: string;
    accepted?: string[];
    strokes?: string[];
    pitch_contour?: number[];
    duration_ms?: number;
  };
}

export interface FsrsModalitySummary {
  modality: string;
  state: string;
  reps: number;
  lapses: number;
  stability: number;
  difficulty: number;
  due_at: string | null;
}

export interface LanguageBundle {
  pack_id: string;
  locale: string;
  version: string;
  title: string;
  content_hash: string;
  manifest?: PackManifest;
  known_item_ids?: string[];
  items: PackItem[];
  fsrs_summary?: Record<string, FsrsModalitySummary[]>;
}

export type ItemProgressState = "stabilized" | "learned" | "due" | "learning" | "new";

export interface RoadmapUnitItem {
  item: PackItem;
  state: ItemProgressState;
  label: string;
  sublabel: string;
}

export interface RoadmapUnitView {
  unitId: string;
  stepNumber: number;
  title: string;
  summary: string;
  level: string;
  status: "completed" | "current" | "upcoming";
  items: RoadmapUnitItem[];
  totalCount: number;
  stabilizedCount: number;
  learnedCount: number;
  learningCount: number;
  dueCount: number;
  pct: number;
  practiceItemIds: string[];
  handwritingItemIds: string[];
  passageItemIds: string[];
  audioItemIds: string[];
  skills: string[];
}

export interface RoadmapStageView {
  stageId: string;
  level: string;
  title: string;
  summary: string;
  units: RoadmapUnitView[];
  totalCount: number;
  stabilizedCount: number;
  learnedCount: number;
  learningCount: number;
  dueCount: number;
  pct: number;
}

export interface LanguageRoadmapView {
  language: LanguageCatalogEntry;
  stages: RoadmapStageView[];
  totalCount: number;
  stabilizedCount: number;
  learnedCount: number;
  learningCount: number;
  dueCount: number;
  pct: number;
  nextUnit: RoadmapUnitView | null;
}

function cleanPackTitle(raw: string): string {
  return raw
    .replace(/\s+starter\s+pack$/i, "")
    .replace(/\s+language\s+pack$/i, "")
    .replace(/\s+pack$/i, "")
    .trim();
}

export function describeLanguage(input: {
  pack_id: string;
  locale?: string;
  title?: string;
  manifest?: PackManifest;
}): LanguageCatalogEntry {
  const baseCode = (input.locale || input.pack_id).split(/[-_]/)[0]?.toLowerCase() ?? input.pack_id;
  const preset = LANGUAGE_CATALOG[input.pack_id] ?? LANGUAGE_CATALOG[baseCode];
  const fromManifest = input.manifest?.language;

  let fallbackName = input.title ? cleanPackTitle(input.title) : "";
  if (!fallbackName) {
    try {
      fallbackName =
        new Intl.DisplayNames(["en"], { type: "language" }).of(baseCode) ?? input.pack_id.toUpperCase();
    } catch {
      fallbackName = input.pack_id.toUpperCase();
    }
  }

  const name = fromManifest?.name?.trim() || preset?.name || fallbackName;
  const nativeName = fromManifest?.native_name?.trim() || preset?.nativeName || "";
  const tagline =
    fromManifest?.tagline?.trim() ||
    preset?.tagline ||
    input.manifest?.description?.trim() ||
    "Step-by-step script, vocabulary, grammar, graded reading & listening";
  const keywords = Array.from(
    new Set(
      [
        name.toLowerCase(),
        nativeName.toLowerCase(),
        baseCode,
        input.pack_id.toLowerCase(),
        ...(preset?.keywords ?? []),
      ].filter(Boolean),
    ),
  );

  return { name, nativeName, tagline, keywords };
}

export function formatLevelBadge(level: string): string {
  return level.trim().toUpperCase();
}

export function describeItem(item: PackItem): { label: string; sublabel: string } {
  const p = item.payload;
  switch (item.kind) {
    case "script":
      return { label: p.glyph ?? item.item_id, sublabel: p.reading ?? "Script" };
    case "radical":
      return { label: p.glyph ?? item.item_id, sublabel: p.meaning ?? "Radical" };
    case "vocab":
      return { label: p.written ?? item.item_id, sublabel: p.meaning ?? p.reading ?? "Word" };
    case "morphology":
      return { label: p.lemma ?? item.item_id, sublabel: p.meaning ?? p.reading ?? "Form" };
    case "cloze":
      return { label: p.prompt ?? item.item_id, sublabel: "Grammar in context" };
    case "passage":
      return { label: item.annotated?.title ?? p.title ?? item.item_id, sublabel: "Story" };
    case "audio":
      return { label: p.text ?? item.item_id, sublabel: p.translation ?? "Listening" };
  }
}

export function itemProgressState(
  itemId: string,
  knownSet: Set<string>,
  fsrsSummary: Record<string, FsrsModalitySummary[]>,
  nowMs = Date.now(),
): ItemProgressState {
  if (knownSet.has(itemId)) return "stabilized";
  const rows = fsrsSummary[itemId] ?? [];
  const started = rows.filter((r) => r.state !== "new" || r.reps > 0);
  if (!started.length) return "new";
  const isDue = started.some((r) => r.due_at && Date.parse(r.due_at) <= nowMs);
  if (isDue) return "due";
  const isReviewed = started.some((r) => r.state === "review");
  return isReviewed ? "learned" : "learning";
}

function synthesizeStages(bundle: LanguageBundle): ManifestRoadmapStage[] {
  const levels = bundle.manifest?.levels?.length
    ? bundle.manifest.levels
    : Array.from(new Set(bundle.items.map((i) => i.level)));
  const lessons = bundle.manifest?.lessons ?? [];

  return levels.map((level, idx) => {
    const levelItems = bundle.items.filter((i) => i.level === level);
    const levelLessons = lessons.filter((l) => l.level === level);
    const used = new Set<string>();
    const units: ManifestRoadmapUnit[] = [];

    const scripts = levelItems.filter((i) => i.kind === "script" || i.kind === "radical");
    if (scripts.length) {
      for (const s of scripts) used.add(s.item_id);
      units.push({
        unit_id: `${level}_scripts`,
        title: `Unit · Script & Characters (${formatLevelBadge(level)})`,
        summary: "Learn character shapes, stroke order, and sound/meaning cues.",
        item_ids: scripts.map((i) => i.item_id),
      });
    }

    for (const lesson of levelLessons) {
      const ids = lesson.item_ids.filter(
        (id) => !used.has(id) && levelItems.some((item) => item.item_id === id),
      );
      if (ids.length) {
        for (const id of ids) used.add(id);
        units.push({
          unit_id: `${level}_${lesson.lesson_id}`,
          title: lesson.title,
          summary: lesson.description || "Vocabulary, grammar forms, and comprehension.",
          item_ids: ids,
        });
      }
    }

    const remainingCore = levelItems.filter(
      (i) => !used.has(i.item_id) && i.kind !== "passage" && i.kind !== "audio",
    );
    if (remainingCore.length) {
      for (const i of remainingCore) used.add(i.item_id);
      units.push({
        unit_id: `${level}_core`,
        title: `Unit · Vocabulary & Grammar (${formatLevelBadge(level)})`,
        summary: "Core words, inflections, and sentence patterns for this stage.",
        item_ids: remainingCore.map((i) => i.item_id),
      });
    }

    const immersion = levelItems.filter((i) => !used.has(i.item_id));
    if (immersion.length) {
      units.push({
        unit_id: `${level}_immersion`,
        title: `Unit · Graded Stories & Listening (${formatLevelBadge(level)})`,
        summary: "Read comprehensible passages and shadow spoken phrases.",
        item_ids: immersion.map((i) => i.item_id),
      });
    }

    return {
      stage_id: `stage_${level}`,
      level,
      title: `Stage ${idx + 1} · ${idx === 0 ? "Foundations" : "Building Fluency"}`,
      summary: `Complete the ${formatLevelBadge(level)} units and stabilize reviews toward the unseen Atma Level Exam.`,
      units,
    };
  });
}

const DRILLABLE_KINDS = new Set(["vocab", "cloze", "morphology", "script", "radical"]);

export function buildLanguageRoadmap(bundle: LanguageBundle, nowMs = Date.now()): LanguageRoadmapView {
  const language = describeLanguage(bundle);
  const itemsById = new Map(bundle.items.map((item) => [item.item_id, item]));
  const knownSet = new Set(bundle.known_item_ids ?? []);
  const fsrsSummary = bundle.fsrs_summary ?? {};

  const rawStages = bundle.manifest?.roadmap?.length ? bundle.manifest.roadmap : synthesizeStages(bundle);

  // Ensure any items added to a pack outside explicit units still surface cleanly in their level's stage.
  const referenced = new Set<string>();
  for (const st of rawStages) {
    for (const u of st.units) {
      for (const id of u.item_ids) referenced.add(id);
    }
  }

  let stepCounter = 0;
  let assignedCurrent = false;
  let nextUnit: RoadmapUnitView | null = null;

  const stages: RoadmapStageView[] = rawStages
    .map((stage) => {
      const extraForLevel = bundle.items
        .filter((i) => i.level === stage.level && !referenced.has(i.item_id))
        .map((i) => i.item_id);
      const rawUnits = extraForLevel.length
        ? [
            ...stage.units,
            {
              unit_id: `${stage.stage_id}_extra`,
              title: `Additional ${formatLevelBadge(stage.level)} Practice`,
              summary: "Extra practice items in this stage.",
              item_ids: extraForLevel,
            },
          ]
        : stage.units;

      const units: RoadmapUnitView[] = [];
      for (const rawUnit of rawUnits) {
        const resolvedItems = rawUnit.item_ids
          .map((id) => itemsById.get(id))
          .filter((it): it is PackItem => Boolean(it));
        if (!resolvedItems.length) continue;

        stepCounter += 1;
        const unitItems: RoadmapUnitItem[] = resolvedItems.map((item) => {
          const { label, sublabel } = describeItem(item);
          return {
            item,
            state: itemProgressState(item.item_id, knownSet, fsrsSummary, nowMs),
            label,
            sublabel,
          };
        });

        const totalCount = unitItems.length;
        const stabilizedCount = unitItems.filter((u) => u.state === "stabilized").length;
        const learnedCount = unitItems.filter(
          (u) => u.state === "stabilized" || u.state === "learned",
        ).length;
        const dueCount = unitItems.filter((u) => u.state === "due").length;
        const learningCount = unitItems.filter((u) => u.state === "learning").length;
        const pct = totalCount ? Math.round((100 * learnedCount) / totalCount) : 0;

        const isDone = totalCount > 0 && learnedCount === totalCount && dueCount === 0;
        let status: RoadmapUnitView["status"] = "upcoming";
        if (isDone) {
          status = "completed";
        } else if (!assignedCurrent) {
          status = "current";
          assignedCurrent = true;
        }

        const practiceItemIds = resolvedItems
          .filter((i) => DRILLABLE_KINDS.has(i.kind))
          .map((i) => i.item_id);
        const handwritingItemIds = resolvedItems
          .filter((i) => i.kind === "script" && Boolean(i.payload.strokes?.length))
          .map((i) => i.item_id);
        const passageItemIds = resolvedItems.filter((i) => i.kind === "passage").map((i) => i.item_id);
        const audioItemIds = resolvedItems
          .filter((i) => i.kind === "audio" && Boolean(i.asset_url && i.payload.pitch_contour?.length))
          .map((i) => i.item_id);

        const skills: string[] = [];
        if (handwritingItemIds.length) skills.push("Script & Strokes");
        if (resolvedItems.some((i) => i.kind === "vocab" || i.kind === "radical")) skills.push("Vocabulary");
        if (resolvedItems.some((i) => i.kind === "morphology" || i.kind === "cloze")) skills.push("Grammar");
        if (passageItemIds.length) skills.push("Stories");
        if (audioItemIds.length) skills.push("Shadowing");

        const unitView: RoadmapUnitView = {
          unitId: rawUnit.unit_id,
          stepNumber: stepCounter,
          title: rawUnit.title,
          summary: rawUnit.summary?.trim() || "Guided practice unit.",
          level: stage.level,
          status,
          items: unitItems,
          totalCount,
          stabilizedCount,
          learnedCount,
          learningCount,
          dueCount,
          pct,
          practiceItemIds,
          handwritingItemIds,
          passageItemIds,
          audioItemIds,
          skills,
        };
        if (!nextUnit && status === "current") {
          nextUnit = unitView;
        }
        units.push(unitView);
      }

      const stageTotal = units.reduce((acc, u) => acc + u.totalCount, 0);
      const stageStabilized = units.reduce((acc, u) => acc + u.stabilizedCount, 0);
      const stageLearned = units.reduce((acc, u) => acc + u.learnedCount, 0);
      const stageLearning = units.reduce((acc, u) => acc + u.learningCount, 0);
      const stageDue = units.reduce((acc, u) => acc + u.dueCount, 0);

      return {
        stageId: stage.stage_id,
        level: stage.level,
        title: stage.title,
        summary: stage.summary?.trim() || "",
        units,
        totalCount: stageTotal,
        stabilizedCount: stageStabilized,
        learnedCount: stageLearned,
        learningCount: stageLearning,
        dueCount: stageDue,
        pct: stageTotal ? Math.round((100 * stageLearned) / stageTotal) : 0,
      };
    })
    .filter((s) => s.units.length > 0);

  if (!nextUnit && stages[0]?.units[0]) {
    nextUnit = stages[0].units[0];
  }

  const allStates = bundle.items.map((item) => itemProgressState(item.item_id, knownSet, fsrsSummary, nowMs));
  const totalCount = bundle.items.length;
  const stabilizedCount = allStates.filter((s) => s === "stabilized").length;
  const learnedCount = allStates.filter((s) => s === "stabilized" || s === "learned").length;
  const dueCount = allStates.filter((s) => s === "due").length;
  const learningCount = allStates.filter((s) => s === "learning").length;

  return {
    language,
    stages,
    totalCount,
    stabilizedCount,
    learnedCount,
    learningCount,
    dueCount,
    pct: totalCount ? Math.round((100 * learnedCount) / totalCount) : 0,
    nextUnit,
  };
}
