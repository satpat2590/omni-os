import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Connection, Exam, ExamQuestion, ExamSession } from "../api/client";
import { Exams } from "./Exams";

const CONN: Connection = {
  bridge: "http://127.0.0.1:8788",
  credential: "tok",
  connectionId: "c1",
  name: "Test",
  permissions: ["read", "check_in", "manage", "confirm"],
};

const EXAM: Exam = {
  id: "japanese",
  name: "Japanese",
  node: "mental/languages/japanese",
  language: "ja",
  speech: "ja-JP",
  note: "Not the JLPT.",
  author: "",
  pass_overall: 80,
  pass_skill: 60,
  level: null,
  tested: false,
  levels: [
    { id: "kana", name: "Kana", description: "Read kana.", questions: 2, skills: ["hiragana"], latest: null },
    {
      id: "n5",
      name: "About JLPT N5",
      description: "Basics.",
      questions: 2,
      skills: ["grammar"],
      latest: null,
    },
  ],
  skills: [
    { id: "hiragana", name: "Hiragana", strand: "script", node: "h", tested: true },
    { id: "grammar", name: "Grammar", strand: "grammar", node: "g", tested: true },
    { id: "speaking", name: "Speaking", strand: "speaking", node: "s", tested: false },
  ],
  open_session: null,
  history: [],
};

const TYPED: ExamQuestion = {
  position: 1,
  level: "kana",
  skill: "hiragana",
  type: "typed",
  instruction: "Type how this is read.",
  prompt: "し",
  prompt_target: true,
  answered: false,
};
const CHOICE: ExamQuestion = {
  ...TYPED,
  position: 2,
  type: "choice",
  instruction: "What does this mean?",
  prompt: "ねこ",
  choices: ["cat", "dog", "fish", "car"],
};

const session = (over: Partial<ExamSession>): ExamSession => ({
  id: "s1",
  exam: "japanese",
  kind: "placement",
  level: "kana",
  skill: null,
  status: "open",
  started_at: "2026-12-23T00:00:00Z",
  finished_at: null,
  result: null,
  questions: [TYPED, CHOICE],
  ...over,
});

/** Serve these sessions in turn, one per POST, and record what was sent. */
function serve(exam: Exam, sessions: ExamSession[]) {
  const sent: Array<{ path: string; body: unknown }> = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const path = new URL(url).pathname;
      if (init?.method !== "POST") return new Response(JSON.stringify([exam]), { status: 200 });
      sent.push({ path, body: init.body ? JSON.parse(String(init.body)) : null });
      return new Response(JSON.stringify(sessions.shift()), { status: 200 });
    }),
  );
  return sent;
}

describe("Exams", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it("sits a placement test from the first question to the result", async () => {
    const finished = vi.fn();
    const sent = serve(EXAM, [
      session({}),
      session({ questions: [{ ...TYPED, answered: true }, CHOICE] }),
      session({
        status: "finished",
        finished_at: "2026-12-23T00:05:00Z",
        result: {
          levels: [
            {
              level: "kana",
              correct: 1,
              total: 2,
              passed: false,
              skills: { hiragana: { correct: 1, total: 2 } },
              not_tested: [],
            },
          ],
        },
        questions: [
          { ...TYPED, answered: true, response: "shi", correct: true, answer: "shi" },
          { ...CHOICE, answered: true, response: null, correct: false, answer: "cat" },
        ],
      }),
    ]);
    render(<Exams conn={CONN} onFinished={finished} />);
    expect(await screen.findByText("Not tested yet")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Find my level" }));

    fireEvent.change(await screen.findByLabelText("Your answer"), { target: { value: "shi" } });
    fireEvent.click(screen.getByRole("button", { name: "Answer" }));
    expect(await screen.findByText("ねこ")).toHaveAttribute("lang", "ja");
    expect(screen.queryByText(/The answer is/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "I don't know" }));

    expect(await screen.findByRole("heading", { name: "Kana: not passed yet" })).toBeInTheDocument();
    expect(screen.getByText("Hiragana 1/2")).toBeInTheDocument();
    expect(screen.getByText(/You didn't know/)).toBeInTheDocument();
    expect(finished).toHaveBeenCalledOnce();
    // jsdom has no voice, so listening is left out rather than failed.
    expect(sent.map((s) => s.body)).toEqual([
      { exam: "japanese", audio: false, kind: "placement" },
      { position: 1, response: "shi" },
      { position: 2, response: null },
    ]);
  });

  it("shows the answer in a skill check before moving on", async () => {
    const check = { kind: "check", skill: "hiragana" } as const;
    const answered = { ...CHOICE, answered: true, response: "dog", correct: false, answer: "cat" };
    const sent = serve(EXAM, [
      session({ ...check, questions: [CHOICE, { ...TYPED, position: 3 }] }),
      session({ ...check, questions: [answered, { ...TYPED, position: 3 }] }),
    ]);
    render(<Exams conn={CONN} onFinished={() => {}} />);
    fireEvent.click(await screen.findByRole("button", { name: "Hiragana" }));
    fireEvent.click(await screen.findByRole("button", { name: "dog" }));
    expect(await screen.findByRole("status")).toHaveTextContent("The answer is cat");
    expect(screen.getByRole("button", { name: "cat" })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "Next" }));
    expect(await screen.findByText("し")).toBeInTheDocument();
    expect(sent[0]?.body).toMatchObject({ kind: "check", level: "kana", skill: "hiragana" });
  });

  it("offers an open exam again, and shows results only to a device that can't confirm", async () => {
    serve({ ...EXAM, open_session: "s1", level: "kana", tested: true }, []);
    const { unmount } = render(<Exams conn={CONN} onFinished={() => {}} />);
    expect(await screen.findByRole("button", { name: "Continue your exam" })).toBeEnabled();
    expect(screen.getByText("Your level: Kana")).toBeInTheDocument();
    unmount();

    render(<Exams conn={{ ...CONN, permissions: ["read"] }} onFinished={() => {}} />);
    await waitFor(() => expect(screen.getByText(/can't sit exams/)).toBeInTheDocument());
    expect(screen.getByRole("button", { name: "Continue your exam" })).toBeDisabled();
  });
  it.each([
    ["japanese", "n5", "n5"],
    ["unknown", "n5", "kana"],
    ["japanese", "stale", "kana"],
  ])("validates exam link %s / %s without starting an exam", async (exam, level, expected) => {
    const sent = serve(EXAM, []);
    render(<Exams conn={CONN} requested={{ exam, level }} onFinished={() => {}} />);
    expect(await screen.findByRole("combobox")).toHaveValue(expected);
    expect(sent).toHaveLength(0);
  });
});
