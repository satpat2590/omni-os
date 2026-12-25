import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { api, type Connection, type Exam, type ExamOffer, type ExamSession } from "../api/client";
import { ExamOfferDialog } from "./ExamOffer";

const conn = {
  bridge: "https://b.example.test",
  credential: "c",
  permissions: ["read", "confirm"],
} as Connection;
const offer = {
  id: "o",
  status: "open",
  from: "Gyani",
  reason: "You practised greetings all week.",
  exam: "guide-amharic",
  exam_name: "Amharic",
  exam_author: "Gyani",
  kind: "check",
  level_name: "First words",
  skill_name: "Greetings",
  questions: 10,
  task: "Learn Amharic",
} as ExamOffer;
const exam = {
  id: "guide-amharic",
  name: "Amharic",
  author: "Gyani",
  speech: "",
  language: "am",
  levels: [{ id: "l", name: "First words" }],
  skills: [{ id: "g", name: "Greetings" }],
} as unknown as Exam;
const session = {
  id: "s",
  exam: "guide-amharic",
  kind: "check",
  level: "l",
  skill: "g",
  status: "open",
  questions: [
    {
      position: 1,
      level: "l",
      skill: "g",
      type: "choice",
      instruction: "Pick",
      prompt: "ሰላም",
      choices: ["Hello", "Water"],
      answered: false,
    },
  ],
} as unknown as ExamSession;

beforeEach(() => {
  vi.spyOn(api, "listExamOffers").mockResolvedValue([offer]);
  vi.spyOn(api, "listExams").mockResolvedValue([exam]);
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

it("asks first, says who wrote the questions, and opens the exam on yes", async () => {
  const reply = vi.spyOn(api, "replyToExamOffer").mockResolvedValue({ session });
  render(<ExamOfferDialog conn={conn} onFinished={() => {}} />);
  expect(await screen.findByText(/nobody has reviewed them/)).toBeTruthy();
  expect(screen.queryByText("ሰላም")).toBeNull();
  await userEvent.click(screen.getByText("Take the exam"));
  expect(await screen.findByText("ሰላም")).toBeTruthy();
  expect(reply).toHaveBeenCalledWith(conn, "o", { accept: true, audio: true });
});

it("tells the bridge about a no and closes", async () => {
  const reply = vi.spyOn(api, "replyToExamOffer").mockResolvedValue({ session: null });
  render(<ExamOfferDialog conn={conn} onFinished={() => {}} />);
  await userEvent.click(await screen.findByText("No thanks"));
  await waitFor(() => expect(screen.queryByText("No thanks")).toBeNull());
  expect(reply).toHaveBeenCalledWith(conn, "o", { accept: false, audio: true });
});

it("stays quiet on a device that can't sit exams", () => {
  render(<ExamOfferDialog conn={{ ...conn, permissions: ["read"] }} onFinished={() => {}} />);
  expect(api.listExamOffers).not.toHaveBeenCalled();
});
