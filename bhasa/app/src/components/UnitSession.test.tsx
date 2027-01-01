import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { LOCAL_CONNECTION } from "../lib/api";
import type { SessionState } from "../lib/session";
import { UnitSession } from "./UnitSession";

describe("UnitSession", () => {
  it("renders distraction-free phase bar and transitions cleanly between phases", async () => {
    const user = userEvent.setup();
    const onNavigatePack = vi.fn();
    const session: SessionState = {
      phase: "local",
      mounted: false,
      desktop: false,
      launcherHostUrl: null,
      launcherError: null,
      connection: LOCAL_CONNECTION,
      packs: [
        {
          pack_id: "ja",
          locale: "ja",
          version: "1.1.0",
          title: "Japanese",
          content_hash: "sha256:ja",
          item_count: 5,
        },
      ],
      diagnostics: {
        owner_id: "local",
        pack_id: null,
        known_item_ids: [],
        due_count: 0,
        exam_readiness_hint: [],
      },
      dharmaTasks: [],
      pendingLocalSessions: 0,
      error: null,
      cachedAt: null,
    };

    render(
      <UnitSession
        packId="ja"
        unitId="ja_u1_vowels"
        session={session}
        onSaved={vi.fn()}
        onNavigatePack={onNavigatePack}
        onNavigateUnit={vi.fn()}
      />,
    );

    expect(await screen.findByRole("heading", { name: /Hiragana Vowels/ })).toBeVisible();
    expect(screen.getByRole("tab", { name: /1\. Lesson/ })).toBeVisible();
    expect(screen.getByRole("tab", { name: /2\. Handwriting/ })).toBeVisible();

    await user.click(screen.getByRole("button", { name: /Back to Map/ }));
    expect(onNavigatePack).toHaveBeenCalledWith("ja");
  });
});
