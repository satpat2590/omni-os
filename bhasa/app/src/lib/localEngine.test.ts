import { beforeEach, describe, expect, it, vi } from "vitest";
import { LOCAL_CONNECTION } from "./api";
import { checkCardLocally, getLesson, type Receipt } from "./lesson";
import {
  buildLocalCheckpointQuiz,
  getLocalDiagnostics,
  getPendingLocalSessionCount,
  handleLocalBhasaRequest,
  listLocalPackSummaries,
  syncLocalSessionsToOmni,
} from "./localEngine";
import { buildLanguageRoadmap, type LanguageBundle } from "./roadmap";
import { clearBhasaStorage, type HostConnection } from "./storage";

describe("localEngine", () => {
  beforeEach(async () => {
    await clearBhasaStorage();
  });

  it("exposes bundled Japanese and Hindi packs with roadmaps and audio URLs", async () => {
    const summaries = listLocalPackSummaries();
    expect(summaries.map((p) => p.pack_id)).toEqual(["ja", "hi"]);

    const ja = await handleLocalBhasaRequest<{
      pack_id: string;
      manifest?: { roadmap?: { units: { unit_id: string }[] }[] };
      items: { item_id: string; kind: string; asset_url?: string }[];
    }>("GET", "/api/bhasa/packs/ja?include_annotated=true");
    expect(ja.manifest?.roadmap?.length).toBeGreaterThan(0);
    const audio = ja.items.find((i) => i.kind === "audio");
    expect(audio?.asset_url).toMatch(/^\.\/packs\/ja\/audio\/.+\.wav$/);
  });

  it("updates local FSRS state, queues pending sessions, and syncs to Omni", async () => {
    const receipt = await handleLocalBhasaRequest<{
      correct_count: number;
      results: { item_id: string; correct: boolean; due_at: string | null }[];
    }>("POST", "/api/bhasa/sessions", {
      session_id: "bhasa:local1",
      pack_id: "ja",
      modality: "practice",
      attempts: [{ item_id: "hira.a", response: "a", hint_used: false }],
    });
    expect(receipt.correct_count).toBe(1);
    expect(receipt.results[0]?.correct).toBe(true);
    expect(await getPendingLocalSessionCount()).toBe(1);

    const diag = await getLocalDiagnostics("ja");
    expect(diag.learned_item_ids).toContain("hira.a");

    const conn: HostConnection = {
      bridge: "https://host.example",
      connectionId: "c1",
      credential: "tok",
      name: "Host",
      permissions: ["read", "confirm"],
      source: "bhasa",
    };
    const submitFn = vi.fn(async () => ({ correct_count: 1, results: [] }));
    const synced = await syncLocalSessionsToOmni(conn, submitFn);
    expect(synced).toEqual({ synced: 1, failed: 0 });
    expect(await getPendingLocalSessionCount()).toBe(0);
  });

  it("builds deterministic local checkpoint quizzes", () => {
    const quiz = buildLocalCheckpointQuiz("ja", { unitId: "ja_u1_vowels" });
    expect(quiz.length).toBeGreaterThan(0);
    expect(quiz[0]?.choices).toContain(quiz[0]?.answer);
  });
});

it.each(["ja", "hi"])(
  "opens every bundled %s story with questions and learner-specific glosses",
  async (pack) => {
    const { buildAnnotatedPassage } = await import("./localEngine");
    const bundle = await handleLocalBhasaRequest<import("./roadmap").LanguageBundle>(
      "GET",
      `/api/bhasa/packs/${pack}?include_annotated=true`,
    );
    const stories = bundle.items.filter((i) => i.kind === "passage");
    expect(stories.length).toBeGreaterThanOrEqual(3);
    for (const story of stories) {
      expect(story.payload.questions?.length).toBeGreaterThan(0);
      expect(story.annotated?.tokens.length).toBeGreaterThan(0);
      const token = story.annotated?.tokens.find((t) => t.item_id);
      if (!token?.item_id) throw new Error("Expected a linked word");
      expect(token.show_gloss).toBe(true);
      const learned = buildAnnotatedPassage(story, bundle.items, [token.item_id]);
      expect(learned?.tokens.find((t) => t.item_id === token.item_id)?.show_gloss).toBe(false);
    }
  },
);

describe("offline grammar forms", () => {
  beforeEach(async () => {
    await clearBhasaStorage();
  });

  const bundle = (pack: string) => handleLocalBhasaRequest<LanguageBundle>("GET", `/api/bhasa/packs/${pack}`);

  const grade = async (pack: string, item_id: string, form_id: string, response: string) => {
    const receipt = await handleLocalBhasaRequest<Receipt>("POST", "/api/bhasa/sessions", {
      session_id: `bhasa:${item_id}:${form_id}`,
      pack_id: pack,
      modality: "practice",
      attempts: [{ item_id, form_id, response, hint_used: false }],
    });
    return receipt.results[0];
  };

  it.each(["ja", "hi"])("bundles a prompt and answers for every %s grammar form", async (pack) => {
    const items = (await bundle(pack)).items.filter((i) => i.kind === "morphology");
    expect(items.length).toBeGreaterThan(0);
    for (const item of items) {
      const { forms } = item.payload as { forms: unknown[] };
      for (const form of forms) {
        expect(form).toEqual({
          form_id: expect.any(String),
          prompt: expect.stringContaining("->"),
          accepted: expect.arrayContaining([expect.any(String)]),
        });
      }
    }
  });

  it("previews and grades an ichidan verb", async () => {
    const { queue } = await handleLocalBhasaRequest<{
      queue: { item_id: string; drill_preview?: { form_id: string; prompt: string } }[];
    }>("GET", "/api/bhasa/drill?pack=ja&modality=practice&limit=5000");
    expect(queue.find((d) => d.item_id === "morph.taberu")?.drill_preview).toEqual({
      form_id: "polite",
      prompt: "食べる (to eat) -> polite present (-masu)",
    });

    expect(await grade("ja", "morph.taberu", "polite", "食べます")).toMatchObject({ correct: true });
    expect(await grade("ja", "morph.taberu", "te_form", "たべて")).toMatchObject({ correct: true });
    expect(await grade("ja", "morph.taberu", "past", "食べる")).toMatchObject({
      correct: false,
      expected: "食べた",
    });
  });

  it("grades a godan irregular", async () => {
    expect(await grade("ja", "morph.iku", "past", "行った")).toMatchObject({ correct: true });
    expect(await grade("ja", "morph.iku", "te_form", "いって")).toMatchObject({ correct: true });
    expect(await grade("ja", "morph.iku", "past", "行いた")).toMatchObject({
      correct: false,
      expected: "行った",
    });
  });

  it("grades a Hindi noun in Devanagari or romanised", async () => {
    expect(await grade("hi", "morph.ladka", "plural", "लड़के")).toMatchObject({ correct: true });
    expect(await grade("hi", "morph.ladka", "oblique_pl", "ladkon")).toMatchObject({ correct: true });
    expect(await grade("hi", "morph.ladka", "oblique_pl", "लड़के")).toMatchObject({
      correct: false,
      expected: "लड़कों",
    });
  });

  it("quizzes and completes Japanese Unit 16", async () => {
    const unit = async () => {
      const units = buildLanguageRoadmap(await bundle("ja")).stages.flatMap((stage) => stage.units);
      const found = units.find((u) => u.unitId === "ja_sent_breakfast");
      if (!found) throw new Error("Expected the breakfast unit");
      return found;
    };
    const { practiceItemIds } = await unit();
    const cards = await getLesson(LOCAL_CONNECTION, "ja", { itemIds: practiceItemIds, level: "n5" });
    expect(cards.map((c) => c.item_id).sort()).toEqual([...practiceItemIds].sort());

    const attempts = cards.map((card) => {
      const form = card.item.payload.forms?.[0];
      const response =
        typeof form === "object" ? (form.accepted[0] ?? "") : (card.item.payload.accepted?.[0] ?? "");
      expect(checkCardLocally(card, response)).toMatchObject({ verifiable: true, correct: true });
      expect(checkCardLocally(card, "x")).toMatchObject({ verifiable: true, correct: false });
      return { item_id: card.item_id, form_id: card.drill_preview?.form_id, response, hint_used: false };
    });
    // A card needs three correct reviews before its unit counts it as learned.
    for (const round of [1, 2, 3]) {
      const receipt = await handleLocalBhasaRequest<Receipt>("POST", "/api/bhasa/sessions", {
        session_id: `bhasa:unit16:${round}`,
        pack_id: "ja",
        modality: "practice",
        attempts,
      });
      expect(receipt.correct_count).toBe(cards.length);
    }
    expect((await unit()).status).toBe("completed");
  });
});
