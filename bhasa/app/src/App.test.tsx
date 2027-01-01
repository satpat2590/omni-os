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

  it("renders unconfigured state when no host is paired", async () => {
    render(<App />);
    expect(await screen.findByRole("heading", { name: /connect to your omni host/i })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /connect host/i })).toHaveAttribute("href", "#/connect");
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
    expect(await screen.findByText("Unit 1 · Hiragana Vowels")).toBeInTheDocument();
    expect(screen.getByText(/Atma Level Exams remain the verified stage gate/i)).toBeInTheDocument();

    // Real GET /api/tasks Dharma goal appears and can be linked persistently.
    const user = userEvent.setup();
    const picker = await screen.findByLabelText("Linked Dharma task");
    await user.selectOptions(picker, "77");
    expect(await screen.findByText(/Linked · 1\/3/)).toBeInTheDocument();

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

it("keeps unpaired study on this device across restarts", async () => {
  await clearBhasaStorage();
  localStorage.clear();
  window.history.replaceState({}, "", "/");
  const user = userEvent.setup();
  const view = render(<App />);
  await user.click(await screen.findByText("Offline starter practice"));
  await user.click(screen.getByText(/Offline · Hindi/));
  await user.type(await screen.findByRole("textbox", { name: /पानी/ }), "water{Enter}");
  await screen.findByText(/1 pending/);
  view.unmount();
  render(<App />);
  expect(await screen.findByText(/1 pending/)).toHaveTextContent("Local only");
});
