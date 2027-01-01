import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { LOCAL_CONNECTION } from "../lib/api";
import { SkillTest } from "./SkillTest";

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("SkillTest", () => {
  it("runs Atma exam session when connected to Omni and refreshes on completion", async () => {
    const user = userEvent.setup();
    const onCompleted = vi.fn();
    const conn = {
      bridge: "https://host.example",
      connectionId: "c1",
      credential: "tok",
      name: "Desktop",
      permissions: ["read", "confirm"],
      source: "bhasa" as const,
    };

    const fetcher = vi.fn(async (url: string, init?: RequestInit) => {
      if (url.endsWith("/api/exams/sessions") && init?.method === "POST") {
        return Response.json({
          id: "ex-1",
          exam: "japanese",
          kind: "check",
          level: "kana",
          skill: "hiragana",
          status: "open",
          questions: [
            {
              position: 0,
              instruction: "Choose the reading",
              prompt: "あ",
              choices: ["a", "i", "u"],
              answered: false,
            },
          ],
        });
      }
      if (url.endsWith("/api/exams/sessions/ex-1/answers")) {
        return Response.json({
          id: "ex-1",
          exam: "japanese",
          kind: "check",
          level: "kana",
          skill: "hiragana",
          status: "finished",
          result: { passed: true, score: 100 },
          questions: [
            {
              position: 0,
              prompt: "あ",
              answered: true,
              correct: true,
              answer: "a",
            },
          ],
        });
      }
      return Response.json({});
    });
    vi.stubGlobal("fetch", fetcher);

    render(
      <SkillTest
        conn={conn}
        packId="ja"
        title="Hiragana Skill Check"
        kind="check"
        level="kana"
        skill="hiragana"
        soulTreeNode="mental/languages/japanese/hiragana"
        onCompleted={onCompleted}
        onClose={vi.fn()}
      />,
    );

    expect(await screen.findByText("あ")).toBeVisible();
    await user.click(screen.getByRole("button", { name: "a" }));
    expect(await screen.findByText(/Skill Test Passed · Soul Tree Updated/)).toBeVisible();
    expect(onCompleted).toHaveBeenCalledOnce();
  });

  it("runs a deterministic local checkpoint quiz when standalone", async () => {
    const user = userEvent.setup();
    const onCompleted = vi.fn();

    render(
      <SkillTest
        conn={LOCAL_CONNECTION}
        packId="ja"
        title="Unit 1 Checkpoint"
        kind="check"
        level="kana"
        unitId="ja_u1_vowels"
        onCompleted={onCompleted}
        onClose={vi.fn()}
      />,
    );

    expect(await screen.findByText(/Question 1 of/)).toBeVisible();
    expect(screen.getByText(/Local Checkpoint/)).toBeVisible();
    const buttons = screen.getAllByRole("button").filter((b) => b.textContent !== "Close");
    expect(buttons.length).toBeGreaterThan(0);
    const first = buttons[0];
    if (!first) throw new Error("expected choice button");
    await user.click(first);
    expect(await screen.findByRole("button", { name: /Next question|See result/ })).toBeVisible();
  });
});
