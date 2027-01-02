import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { SessionState } from "../lib/session";
import type { HostConnection } from "../lib/storage";
import { Handwriting } from "./Handwriting";
import { Lesson } from "./Lesson";
import { Reader } from "./Reader";
import { Shadowing } from "./Shadowing";
import { DharmaSyncPanel, markDharmaTaskCheckedInToday, resolveTagIdForSoulTreeNode } from "./StudyContext";
import { UnitSession } from "./UnitSession";

const HOST_CONN: HostConnection = {
  bridge: "https://host.example",
  credential: "tok-1",
  connectionId: "conn-1",
  name: "Bhasa Web",
  permissions: ["read", "manage", "confirm", "check_in"],
  auth: "bearer",
  source: "bhasa",
};

const LOCAL_CONN: HostConnection = {
  bridge: "local://bhasa",
  credential: "",
  connectionId: "local",
  name: "Local Standalone",
  permissions: ["read", "manage", "confirm", "check_in"],
  source: "bhasa",
};

describe("OMNI-520 Dharma sync and tag resolution", () => {
  beforeEach(() => {
    localStorage.clear();
    vi.restoreAllMocks();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("resolves exact tag_id and ancestor fallback from GET /api/tags", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        if (url.endsWith("/api/tags")) {
          return Response.json([
            { id: 10, category: "mental", path: ["Languages"] },
            { id: 11, category: "mental", path: ["Languages", "Japanese"] },
            { id: 12, category: "mental", path: ["Languages", "Japanese", "Kanji"] },
          ]);
        }
        return new Response("not found", { status: 404 });
      }),
    );

    expect(await resolveTagIdForSoulTreeNode(HOST_CONN, "mental/languages/japanese/kanji")).toBe(12);
    expect(await resolveTagIdForSoulTreeNode(HOST_CONN, "mental/languages/japanese/hiragana")).toBe(11);
    expect(await resolveTagIdForSoulTreeNode(HOST_CONN, "physical/strength-training")).toBeUndefined();
    expect(await resolveTagIdForSoulTreeNode(LOCAL_CONN, "mental/languages/japanese/kanji")).toBeUndefined();
  });

  it("creates node-targeted Dharma tasks explicitly and prevents same-day spam check-ins", async () => {
    const user = userEvent.setup();
    const calls: { url: string; method: string; body?: unknown }[] = [];

    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        const method = init?.method ?? "GET";
        const body = init?.body ? JSON.parse(String(init.body)) : undefined;
        calls.push({ url, method, body });
        if (url.endsWith("/api/tags")) {
          return Response.json([{ id: 21, category: "mental", path: ["Languages", "Japanese", "Kanji"] }]);
        }
        if (url.endsWith("/api/tasks") && method === "POST") {
          return Response.json({ id: 77, title: body.title, is_active: true });
        }
        if (url.endsWith("/api/tasks/77/complete") && method === "POST") {
          return Response.json({ ok: true });
        }
        return new Response("not found", { status: 404 });
      }),
    );

    const onTaskLinked = vi.fn();
    const onCheckedIn = vi.fn();
    const onTakeSkillTest = vi.fn();

    const { rerender } = render(
      <DharmaSyncPanel
        conn={HOST_CONN}
        pack="ja"
        sessionId="sess-1"
        summary="Unit 30 · Kanji (5/5 items)"
        soulTreeNode="mental/languages/japanese/kanji"
        defaultTaskTitle="Practice Japanese Kanji"
        onTaskLinked={onTaskLinked}
        onCheckedIn={onCheckedIn}
        onTakeSkillTest={onTakeSkillTest}
      />,
    );

    // Never auto-creates or auto-completes
    expect(calls).toHaveLength(0);
    await user.click(screen.getByRole("button", { name: /Create & link Dharma task/i }));
    await user.click(screen.getByRole("button", { name: "Create & Link" }));

    await waitFor(() => expect(onTaskLinked).toHaveBeenCalledTimes(1));
    const createCall = calls.find((c) => c.url.endsWith("/api/tasks") && c.method === "POST");
    expect(createCall?.body).toMatchObject({
      title: "Practice Japanese Kanji",
      tag_id: 21,
    });
    expect(calls.some((c) => c.url.includes("/complete"))).toBe(false);

    // Once linked, renders Sync to Dharma beside Take Atma Skill Test
    rerender(
      <DharmaSyncPanel
        conn={HOST_CONN}
        pack="ja"
        sessionId="sess-1"
        summary="Unit 30 · Kanji (5/5 items)"
        linkedTaskId={77}
        linkedTaskTitle="Practice Japanese Kanji"
        soulTreeNode="mental/languages/japanese/kanji"
        onTaskLinked={onTaskLinked}
        onCheckedIn={onCheckedIn}
        onTakeSkillTest={onTakeSkillTest}
      />,
    );

    expect(screen.getByText(/unverified attendance check-in/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Take Atma Skill Test" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Sync to Dharma/i }));

    await waitFor(() => expect(onCheckedIn).toHaveBeenCalledWith(77));
    const completeCall = calls.find((c) => c.url.endsWith("/api/tasks/77/complete"));
    expect(completeCall?.body).toMatchObject({
      evidence: {
        source: "bhasa",
        external_id: "sess-1",
        summary: "Unit 30 · Kanji (5/5 items)",
      },
    });

    // Same-day anti-spam guard suppresses duplicate check-in button
    expect(screen.getByText(/Synced to Dharma today/i)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Sync to Dharma/i })).toBeNull();
  });

  it("hides Dharma sync controls in local standalone mode", () => {
    const { container } = render(
      <DharmaSyncPanel
        conn={LOCAL_CONN}
        pack="ja"
        sessionId="sess-local"
        summary="Local session"
        linkedTaskId={1}
        linkedTaskTitle="Practice Japanese"
      />,
    );
    expect(container).toBeEmptyDOMElement();
  });

  it("shows Sync to Dharma on UnitSession complete screen beside Take Skill Test", async () => {
    const user = userEvent.setup();
    const calls: { url: string; method: string }[] = [];

    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        const method = init?.method ?? "GET";
        calls.push({ url, method });
        if (url.includes("/api/bhasa/packs/ja")) {
          return Response.json({
            pack_id: "ja",
            locale: "ja",
            version: "1.2.0",
            title: "Japanese",
            content_hash: "sha256:abc",
            known_item_ids: ["hira.a"],
            fsrs_summary: {},
            manifest: {
              levels: ["n5"],
              roadmap: [
                {
                  stage_id: "foundations_n5",
                  level: "n5",
                  title: "Stage 1",
                  units: [
                    {
                      unit_id: "u1",
                      title: "Unit 1 · Vowels",
                      item_ids: ["hira.a"],
                    },
                  ],
                },
              ],
            },
            items: [
              {
                item_id: "hira.a",
                kind: "script",
                level: "n5",
                soul_tree_node: "mental/languages/japanese/hiragana",
                payload: { glyph: "あ", reading: "a", accepted: ["a"] },
              },
            ],
          });
        }
        if (url.endsWith("/api/tasks/9/complete") && method === "POST") {
          return Response.json({ ok: true });
        }
        return Response.json({});
      }),
    );

    const session: SessionState = {
      phase: "connected",
      mounted: false,
      desktop: false,
      launcherHostUrl: null,
      launcherError: null,
      connection: HOST_CONN,
      packs: [
        {
          pack_id: "ja",
          locale: "ja",
          version: "1.2.0",
          title: "Japanese",
          content_hash: "sha256:abc",
          item_count: 1,
        },
      ],
      diagnostics: null,
      dharmaTasks: [
        {
          id: 9,
          title: "Practice Hiragana",
          is_active: true,
          classification: { node_id: "mental/languages/japanese/hiragana" },
        },
      ],
      pendingLocalSessions: 0,
      error: null,
      cachedAt: null,
    };

    render(
      <UnitSession
        packId="ja"
        unitId="u1"
        session={session}
        onSaved={vi.fn()}
        onNavigatePack={vi.fn()}
        onNavigateUnit={vi.fn()}
      />,
    );

    const completeTab = await screen.findByRole("tab", { name: /2\. Complete/i });
    await user.click(completeTab);
    expect(screen.getByRole("button", { name: /Sync to Dharma: Practice Hiragana/i })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Take Atma Skill Test" })).toBeInTheDocument();
    expect(calls.some((c) => c.url.includes("/complete"))).toBe(false);

    markDharmaTaskCheckedInToday(HOST_CONN, 9);
    await user.click(screen.getByRole("tab", { name: /1\. Lesson/i }));
    await user.click(screen.getByRole("tab", { name: /2\. Complete/i }));
    expect(screen.getByText(/Synced to Dharma today/i)).toBeInTheDocument();
  });

  it("exposes explicit Dharma sync on Lesson, Handwriting, Reader, and Shadowing receipts", async () => {
    const user = userEvent.setup();

    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        if (url.includes("/api/bhasa/drill")) {
          return Response.json({
            queue: [
              {
                item_id: "hira.a",
                kind: "script",
                level: "n5",
                reason: "review",
                item: {
                  item_id: "hira.a",
                  kind: "script",
                  level: "n5",
                  payload: { glyph: "あ", reading: "a", accepted: ["a"] },
                },
              },
            ],
          });
        }
        if (url.includes("/api/bhasa/packs/ja")) {
          return Response.json({
            items: [
              {
                item_id: "hira.a",
                kind: "script",
                payload: { glyph: "あ", reading: "a", strokes: ["M 20 20 L 80 20"] },
              },
              {
                item_id: "passage.1",
                kind: "passage",
                annotated: {
                  title: "Morning",
                  translation: "Good morning.",
                  tokens: [
                    { surface: "おはよう。", reading: "おはよう", gloss: "good morning", show_gloss: false },
                  ],
                  questions: [{ prompt: "Meaning?", accepted: ["good morning"] }],
                },
              },
              {
                item_id: "audio.1",
                kind: "audio",
                asset_url: "/api/bhasa/packs/ja/assets/audio/ohayou.wav",
                payload: {
                  text: "おはよう",
                  reading: "おはよう",
                  translation: "good morning",
                  duration_ms: 800,
                  pitch_contour: [0.2, 0.7],
                  accepted: ["good morning"],
                },
              },
            ],
          });
        }
        if (url.endsWith("/api/bhasa/sessions") && init?.method === "POST") {
          const body = JSON.parse(String(init.body));
          if (body.modality === "writing") {
            return Response.json({
              results: [{ stroke_evaluation: { correct: true, score: 92, feedback: "Clean stroke" } }],
            });
          }
          if (body.modality === "reading") {
            return Response.json({
              correct_count: 1,
              results: [{ item_id: "passage.1", correct: true, expected: "good morning" }],
            });
          }
          if (body.modality === "listening") {
            return Response.json({
              correct_count: 1,
              results: [{ correct: true, expected: "good morning" }],
            });
          }
          return Response.json({
            correct_count: 1,
            results: [{ item_id: "hira.a", correct: true, expected: "a", due_at: null }],
          });
        }
        if (url.includes("/api/bhasa/mined-sentences")) {
          return Response.json({ items: [] });
        }
        if (url.includes("/assets/audio/")) {
          return new Response(new Uint8Array([1, 2, 3]), { status: 200 });
        }
        return Response.json({});
      }),
    );

    // 1. Lesson receipt
    const { unmount: unmountLesson } = render(
      <Lesson
        conn={HOST_CONN}
        pack="ja"
        onSaved={vi.fn()}
        autoStart
        linkedTaskId={12}
        linkedTaskTitle="Practice Kana"
        hideTaskPicker
      />,
    );
    const input = await screen.findByRole("textbox");
    await user.type(input, "a{Enter}");
    await user.click(await screen.findByRole("button", { name: /Finish & save/i }));
    expect(await screen.findByRole("button", { name: /Sync to Dharma: Practice Kana/i })).toBeInTheDocument();
    unmountLesson();

    // 2. Reader receipt
    const { unmount: unmountReader } = render(
      <Reader
        conn={HOST_CONN}
        pack="ja"
        autoOpen
        dharmaTaskId={12}
        dharmaTaskTitle="Practice Kana"
        onSaved={vi.fn()}
      />,
    );
    await user.click(await screen.findByRole("button", { name: /Morning/i }));
    await user.click(await screen.findByRole("button", { name: /Check understanding/i }));
    await user.type(await screen.findByLabelText(/Meaning\?/i), "good morning");
    await user.click(screen.getByRole("button", { name: "Check understanding" }));
    expect(await screen.findByRole("button", { name: /Sync to Dharma: Practice Kana/i })).toBeInTheDocument();
    unmountReader();

    // 3. Shadowing receipt
    const { unmount: unmountShadowing } = render(
      <Shadowing
        conn={HOST_CONN}
        pack="ja"
        autoOpen
        dharmaTaskId={12}
        dharmaTaskTitle="Practice Kana"
        onSaved={vi.fn()}
      />,
    );
    const heardInput = await screen.findByLabelText(/What did you hear\?/i);
    await user.type(heardInput, "good morning");
    await user.click(screen.getByRole("button", { name: "Confirm heard" }));
    expect(await screen.findByRole("button", { name: /Sync to Dharma: Practice Kana/i })).toBeInTheDocument();
    unmountShadowing();

    // 4. Handwriting component renders without Dharma sync in local mode
    render(<Handwriting conn={LOCAL_CONN} pack="ja" onSaved={vi.fn()} />);
    expect(screen.queryByRole("button", { name: /Sync to Dharma/i })).toBeNull();
  });
});
