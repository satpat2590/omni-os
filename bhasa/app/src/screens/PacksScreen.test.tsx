import { render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { SessionState } from "../lib/session";
import { PacksScreen } from "./PacksScreen";

afterEach(() => {
  localStorage.clear();
});

describe("PacksScreen", () => {
  it("shows auto-linked per-language Dharma task titles on Japanese and Hindi roadmap cards", () => {
    const session: SessionState = {
      phase: "connected",
      mounted: false,
      desktop: true,
      launcherHostUrl: null,
      launcherError: null,
      connection: {
        bridge: "https://host.example",
        connectionId: "desktop-1",
        credential: "tok",
        name: "Bhasa Desktop",
        permissions: ["read", "manage", "confirm"],
        source: "bhasa",
      },
      packs: [
        {
          pack_id: "ja",
          locale: "ja",
          version: "1.1.0",
          title: "Japanese",
          content_hash: "sha256:ja",
          item_count: 48,
        },
        {
          pack_id: "hi",
          locale: "hi",
          version: "1.1.0",
          title: "Hindi",
          content_hash: "sha256:hi",
          item_count: 37,
        },
      ],
      diagnostics: {
        owner_id: "1",
        pack_id: null,
        known_item_ids: [],
        due_count: 0,
        exam_readiness_hint: [],
      },
      dharmaTasks: [
        {
          id: 104,
          title: "Learn the Hiragana alphabet",
          is_active: true,
          kind: "task",
          classification: { node_id: "mental/languages/japanese/hiragana" },
        },
        {
          id: 1343,
          title: "Learn the 11 Hindi vowels",
          is_active: true,
          kind: "task",
          classification: { node_id: "mental/languages/hindi/devanagari-script" },
        },
      ],
      pendingLocalSessions: 0,
      error: null,
      cachedAt: null,
    };

    render(<PacksScreen session={session} onRetry={vi.fn()} />);
    expect(screen.getByRole("link", { name: /Japanese/ })).toHaveAttribute("href", "#/languages/ja");
    expect(screen.getByRole("link", { name: /Hindi/ })).toHaveAttribute("href", "#/languages/hi");
    expect(screen.getByText(/Learn the Hiragana alphabet/)).toBeVisible();
    expect(screen.getByText(/Learn the 11 Hindi vowels/)).toBeVisible();
  });
});
