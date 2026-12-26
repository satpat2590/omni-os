import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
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
  from: "Study guide",
  reason: "You practised greetings all week.",
  exam: "guide-amharic",
  exam_name: "Amharic",
  exam_author: "Study guide",
  kind: "check",
  level_name: "First words",
  skill_name: "Greetings",
  questions: 10,
  self_verifies: true,
  task: "Learn Amharic",
} as ExamOffer;
const exam = {
  id: "guide-amharic",
  name: "Amharic",
  author: "Study guide",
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
  sessionStorage.clear();
  vi.useRealTimers();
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

/** Let the ten-second check run. */
async function poll() {
  await act(() => vi.advanceTimersByTimeAsync(10_000));
}

it("keeps quiet after Escape, and waits as a button", async () => {
  vi.useFakeTimers();
  const reply = vi.spyOn(api, "replyToExamOffer");
  render(<ExamOfferDialog conn={conn} onFinished={() => {}} />);
  await poll();
  fireEvent(screen.getByRole("dialog"), new Event("cancel", { cancelable: true }));
  await poll();
  await poll();
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(reply).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText("Study guide offers an exam"));
  expect(screen.getByText("Take the exam")).toBeTruthy();
});

it("never swaps the offer being read, and says when it is gone", async () => {
  vi.useFakeTimers();
  const list = vi.spyOn(api, "listExamOffers").mockResolvedValue([offer]);
  const reply = vi
    .spyOn(api, "replyToExamOffer")
    .mockRejectedValue(new Error("This offer is no longer open"));
  render(<ExamOfferDialog conn={conn} onFinished={() => {}} />);
  await poll();
  list.mockResolvedValue([{ ...offer, id: "o2", exam_name: "Swahili" }]);
  await poll();
  expect(screen.getByText(/Amharic: Greetings/)).toBeTruthy();
  await act(async () => fireEvent.click(screen.getByText("Take the exam")));
  expect(reply).toHaveBeenCalledWith(conn, "o", expect.anything());
  expect(screen.getByRole("alert").textContent).toMatch(/no longer open/);
  expect(screen.queryByText("Take the exam")).toBeNull();
  fireEvent.click(screen.getByText("Close"));
  await poll();
  expect(screen.getByText(/Swahili: Greetings/)).toBeTruthy();
});

it("doesn't open over a form or another exam", async () => {
  vi.useFakeTimers();
  const view = render(<ExamOfferDialog conn={conn} occupiedApp onFinished={() => {}} />);
  await poll();
  expect(screen.queryByText(/Amharic/)).toBeNull();
  view.rerender(<ExamOfferDialog conn={conn} onFinished={() => {}} />);
  await poll();
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(screen.getByText("Study guide offers an exam")).toBeTruthy();
});

it("doesn't open while a field has the keyboard", async () => {
  vi.useFakeTimers();
  render(
    <>
      <input aria-label="note" />
      <ExamOfferDialog conn={conn} onFinished={() => {}} />
    </>,
  );
  screen.getByLabelText("note").focus();
  await poll();
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(screen.getByText("Study guide offers an exam")).toBeTruthy();
});

it("doesn't bring back an offer just answered when a slow check returns", async () => {
  vi.useFakeTimers();
  vi.spyOn(api, "replyToExamOffer").mockResolvedValue({ session: null });
  render(<ExamOfferDialog conn={conn} onFinished={() => {}} />);
  await poll();
  await act(async () => fireEvent.click(screen.getByText("No thanks")));
  await poll(); // the list still says open
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(screen.queryByText("Study guide offers an exam")).toBeNull();
});
