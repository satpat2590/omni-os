import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  buildLocalCheckpointQuiz,
  getLocalDiagnostics,
  getPendingLocalSessionCount,
  handleLocalBhasaRequest,
  listLocalPackSummaries,
  syncLocalSessionsToOmni,
} from "./localEngine";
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
