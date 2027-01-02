import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "./App";
import { saveStandaloneConnection } from "./lib/session";
import { clearBhasaStorage } from "./lib/storage";

describe("Bhasa App", () => {
  beforeEach(async () => {
    await clearBhasaStorage();
    localStorage.clear();
    window.location.hash = "";
    window.history.replaceState({}, "", "/");
    vi.restoreAllMocks();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("opens straight into Language Roadmaps in standalone local mode without a login wall", async () => {
    render(<App />);
    expect(await screen.findByRole("heading", { name: "Language Roadmaps" })).toBeInTheDocument();
    expect(screen.getByText(/Standalone local mode/)).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Japanese" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Hindi" })).toBeInTheDocument();
  });

  it("switches languages and leaves navigation behind during units", async () => {
    const user = userEvent.setup();
    render(<App />);
    await screen.findByRole("heading", { name: "Language Roadmaps" });
    const picker = screen.getByRole("combobox", { name: "Switch language" });
    await user.selectOptions(picker, "ja");
    expect(await screen.findByRole("button", { name: "Storytime" })).toBeVisible();
    await user.selectOptions(picker, "hi");
    expect(await screen.findByRole("heading", { name: "Hindi" })).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Settings" }));
    expect(screen.getByRole("link", { name: "About", hidden: true })).toHaveAttribute("href", "#/about");
    expect(screen.getByRole("link", { name: "Host connection", hidden: true })).toHaveAttribute(
      "href",
      "#/connect",
    );
    await user.keyboard("{Escape}");
    const firstUnit = await screen.findByRole("button", { name: /Unit 1 .*current/ });
    expect(firstUnit).toHaveAttribute("aria-current", "step");
    await user.click(firstUnit);
    const [start] = await screen.findAllByRole("link", { name: /Start Unit/, hidden: true });
    if (!start) throw new Error("Missing start link");
    await user.click(start);
    await waitFor(() => expect(screen.queryByRole("combobox", { name: "Switch language" })).toBeNull());
  });

  it("renders language roadmaps without pack jargon and links real /api/tasks Dharma goals", async () => {
    await saveStandaloneConnection({
      bridge: "https://host.example",
      credential: "tok-1",
      connectionId: "conn-1",
      name: "Bhasa PWA",
      permissions: ["read", "manage", "confirm", "check_in"],
      auth: "bearer",
      source: "bhasa",
    });

    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        if (url.endsWith("/api/bhasa/packs")) {
          return Response.json([
            {
              pack_id: "ja",
              locale: "ja",
              version: "1.2.0",
              title: "Japanese Starter Pack",
              content_hash: "sha256:abc",
              item_count: 2,
            },
            {
              pack_id: "hi",
              locale: "hi",
              version: "1.2.0",
              title: "Hindi Starter Pack",
              content_hash: "sha256:def",
              item_count: 2,
            },
          ]);
        }
        if (url.includes("/api/bhasa/packs/ja")) {
          if (url.includes("/api/mastery")) {
            return Response.json({
              subtree: "mental/languages/japanese",
              rollup: { rank: "developing", demonstrated_score: 40 },
              nodes: [
                {
                  node_id: "mental/languages/japanese/hiragana",
                  projection: {
                    rank: "developing",
                    demonstrated_score: 50,
                    current_score: 50,
                    coverage: 0.5,
                    freshness: 1,
                  },
                },
              ],
            });
          }
          if (url.endsWith("/api/exams")) {
            return Response.json([]);
          }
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
              language: { name: "Japanese", native_name: "日本語" },
              roadmap: [
                {
                  stage_id: "foundations_n5",
                  level: "n5",
                  title: "Stage 1 · Foundations",
                  units: [
                    {
                      unit_id: "ja_u1",
                      title: "Unit 1 · Hiragana Vowels",
                      summary: "Core vowels",
                      item_ids: ["hira.a", "vocab.mizu"],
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
                payload: { glyph: "あ", reading: "a", accepted: ["a"], strokes: ["M 10 10 L 40 40"] },
              },
              {
                item_id: "vocab.mizu",
                kind: "vocab",
                level: "n5",
                payload: { written: "水", reading: "みず", meaning: "water", accepted: ["water"] },
              },
            ],
          });
        }
        if (url.endsWith("/api/tasks") && (!init?.method || init.method === "GET")) {
          // Real /api/tasks shape: classification.node_id + path (no soul_tree_paths field!).
          return Response.json([
            {
              id: 77,
              title: "Practice Japanese 3x a week",
              is_active: true,
              kind: "routine",
              progress: { done: 1, target: 3 },
              classification: {
                node_id: "mental/languages/japanese",
                path: ["Languages", "Japanese"],
              },
            },
            {
              id: 88,
              title: "Morning run",
              is_active: true,
              kind: "task",
              classification: { node_id: "physical/movement", path: ["Movement"] },
            },
          ]);
        }
        if (url.endsWith("/api/tasks") && init?.method === "POST") {
          const body = JSON.parse(String(init.body));
          return Response.json(
            {
              id: 99,
              title: body.title,
              is_active: true,
              kind: "routine",
              classification: { node_id: "mental/languages/japanese", path: ["Languages", "Japanese"] },
            },
            { status: 201 },
          );
        }
        if (url.includes("/api/mastery")) {
          return Response.json({
            subtree: "mental/languages/japanese",
            rollup: { rank: "developing", demonstrated_score: 40 },
            nodes: [
              {
                node_id: "mental/languages/japanese/hiragana",
                projection: {
                  rank: "developing",
                  demonstrated_score: 50,
                  current_score: 50,
                  coverage: 0.5,
                  freshness: 1,
                },
              },
            ],
          });
        }
        if (url.endsWith("/api/exams")) {
          // Real /api/exams shape: a level's latest result counts answers, it has no score field.
          return Response.json([
            {
              id: "japanese",
              name: "Japanese",
              language: "ja",
              pass_overall: 80,
              skills: [],
              levels: [
                {
                  id: "n5",
                  name: "N5",
                  latest: { level: "n5", correct: 27, total: 30, skills: {}, passed: true, not_tested: [] },
                },
              ],
            },
          ]);
        }
        return Response.json({
          owner_id: "1",
          pack_id: null,
          known_item_ids: ["hira.a"],
          due_count: 1,
          exam_readiness_hint: [
            {
              pack_id: "ja",
              level: "n5",
              total_items: 2,
              stable_items: 1,
              readiness_pct: 50,
              ready_for_atma_exam: false,
              note: "Keep practicing due items; Atma Level Exams remain the verified stage gate.",
            },
          ],
        });
      }),
    );

    // Legacy #/packs/ja deep link still resolves cleanly to the Japanese roadmap.
    window.location.hash = "#/packs/ja";
    render(<App />);
    expect(await screen.findByRole("heading", { name: "Japanese" })).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: /Unit 1 · Hiragana Vowels/ })).toBeInTheDocument();

    // Open the compact Omni & Soul Tree drawer to link a real GET /api/tasks Dharma goal.
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: /Dharma · Practice Japanese 3x a week/i }));
    const picker = await screen.findByLabelText("Linked Dharma task");
    await user.selectOptions(picker, "77");
    expect(await screen.findByText(/Linked · 1\/3/)).toBeInTheDocument();
    expect(screen.getByText(/Atma Soul Tree Skills/i)).toBeInTheDocument();
    // demonstrated_score arrives as 0..100 and is shown as it is.
    expect(screen.getByText(/Developing \(50%\)/)).toBeInTheDocument();
    expect(screen.getByText("Passed (90%)")).toBeInTheDocument();

    // Navigate back to All languages — no "Language Packs" jargon.
    await user.click(screen.getByRole("link", { name: /all languages/i }));
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Language Roadmaps" })).toBeInTheDocument();
    });
    expect(screen.getByRole("heading", { name: "Hindi" })).toBeInTheDocument();
    expect(screen.getByText("Practice Japanese 3x a week")).toBeInTheDocument();
  });

  it("allows pairing a standalone host and loading language roadmaps", async () => {
    const user = userEvent.setup();
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        if (url.endsWith("/api/pair")) {
          return new Response(
            JSON.stringify({
              credential: "paired-tok",
              connection_id: "conn-pair",
              name: "Bhasa Phone",
              permissions: ["read", "manage"],
            }),
            { status: 200 },
          );
        }
        if (url.endsWith("/api/bhasa/packs")) {
          return new Response(
            JSON.stringify([
              {
                pack_id: "ja",
                locale: "ja",
                version: "1.2.0",
                title: "Japanese",
                content_hash: "sha256:abc",
                item_count: 48,
              },
            ]),
            { status: 200 },
          );
        }
        return new Response(
          JSON.stringify({
            owner_id: "1",
            pack_id: null,
            known_item_ids: [],
            due_count: 0,
            exam_readiness_hint: [],
          }),
          { status: 200 },
        );
      }),
    );

    window.location.hash = "#/connect";
    render(<App />);

    await user.click(screen.getByRole("button", { name: /pairing code/i }));
    const urlInput = screen.getByLabelText(/omni host url/i);
    await user.clear(urlInput);
    await user.type(urlInput, "https://host.example");
    await user.type(screen.getByLabelText(/pairing code/i), "ABCDE-12345");
    await user.click(screen.getByRole("button", { name: /pair device/i }));

    expect(await screen.findByRole("heading", { name: "Japanese" })).toBeInTheDocument();
  });
});

it("persists standalone local learning progress across restarts", async () => {
  await clearBhasaStorage();
  localStorage.clear();
  window.history.replaceState({}, "", "#/languages/ja/unit/ja_u1_vowels");
  const user = userEvent.setup();
  const view = render(<App />);

  expect(await screen.findByRole("heading", { name: /Hiragana Vowels/ })).toBeVisible();
  await user.click(await screen.findByRole("button", { name: /Skip intro/i }));
  const input = await screen.findByRole("textbox");
  expect(input).toBeVisible();
  view.unmount();

  window.location.hash = "#/languages";
  render(<App />);
  expect(await screen.findByRole("heading", { name: "Language Roadmaps" })).toBeVisible();
  expect(screen.getByText(/Standalone local mode/)).toBeVisible();
});
