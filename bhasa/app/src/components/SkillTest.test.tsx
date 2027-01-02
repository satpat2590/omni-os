import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { LOCAL_CONNECTION } from "../lib/api";
import { SkillTest } from "./SkillTest";

afterEach(() => {
  vi.unstubAllGlobals();
});

const CONN = {
  bridge: "https://host.example",
  connectionId: "c1",
  credential: "tok",
  name: "Desktop",
  permissions: ["read", "confirm"],
  source: "bhasa" as const,
};

/** One question, then `result` in the shape Atma's `/api/exams` sends for this kind of session. */
function stubExam(kind: "check" | "level", result: object) {
  const session = { id: "ex-1", exam: "japanese", kind, level: "n5" };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) =>
      Response.json(
        url.endsWith("/answers")
          ? { ...session, status: "finished", result, questions: [] }
          : {
              ...session,
              status: "open",
              questions: [{ position: 1, prompt: "q1", choices: ["a"], answered: false }],
            },
      ),
    ),
  );
}

function renderExam(kind: "check" | "level") {
  render(
    <SkillTest
      conn={CONN}
      packId="ja"
      title="Exam"
      kind={kind}
      level="n5"
      passOverall={80}
      onCompleted={vi.fn()}
      onClose={vi.fn()}
    />,
  );
}

async function sitExam(kind: "check" | "level") {
  const user = userEvent.setup();
  renderExam(kind);
  await user.click(await screen.findByRole("button", { name: "a" }));
}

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
              position: 1,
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
          result: { correct: 9, total: 10, skills: { hiragana: { correct: 9, total: 10 } } },
          questions: [
            {
              position: 1,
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
        passOverall={80}
        soulTreeNode="mental/languages/japanese/hiragana"
        onCompleted={onCompleted}
        onClose={vi.fn()}
      />,
    );

    expect(await screen.findByText("あ")).toBeVisible();
    // The server numbers questions from 1.
    expect(screen.getByText("Question 1 of 1")).toBeVisible();
    await user.click(screen.getByRole("button", { name: "a" }));
    expect(await screen.findByText(/Skill Test Passed · Soul Tree Updated/)).toBeVisible();
    expect(screen.getByText("Score: 90%")).toBeVisible();
    expect(onCompleted).toHaveBeenCalledOnce();
  });

  it("does not call a skill check below the pass mark a pass", async () => {
    stubExam("check", { correct: 7, total: 10, skills: {} });
    await sitExam("check");
    expect(await screen.findByRole("heading", { name: "Skill Test Completed" })).toBeVisible();
    expect(screen.getByText("Score: 70%")).toBeVisible();
  });

  it("reads a stage exam's verdict and score from its levels", async () => {
    stubExam("level", {
      levels: [{ level: "n5", correct: 26, total: 30, skills: {}, passed: true, not_tested: [] }],
    });
    await sitExam("level");
    expect(await screen.findByText(/Skill Test Passed · Soul Tree Updated/)).toBeVisible();
    expect(screen.getByText("Score: 87%")).toBeVisible();
  });

  it("takes the server's word when a high score still fails a stage exam", async () => {
    stubExam("level", {
      levels: [{ level: "n5", correct: 26, total: 30, skills: {}, passed: false, not_tested: [] }],
    });
    await sitExam("level");
    expect(await screen.findByRole("heading", { name: "Skill Test Completed" })).toBeVisible();
  });

  it("gives no verdict on an answer the server has not marked yet", async () => {
    const user = userEvent.setup();
    const question = (position: number, answered: boolean) => ({
      position,
      prompt: `q${position}`,
      answered,
    });
    const session = { id: "ex-1", exam: "japanese", kind: "level", level: "n5", status: "open" };
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) =>
        Response.json({
          ...session,
          questions: [
            { ...question(1, url.endsWith("/answers")), choices: ["a"] },
            { ...question(2, false), choices: ["a"] },
          ],
        }),
      ),
    );
    renderExam("level");
    await user.click(await screen.findByRole("button", { name: "a" }));
    expect(await screen.findByText("Question 2 of 2")).toBeVisible();
    expect(screen.queryByRole("status")).toBeNull();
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
