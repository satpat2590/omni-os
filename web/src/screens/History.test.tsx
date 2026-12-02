import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import type { Completion, Connection } from "../api/client";
import { History } from "./History";

const conn: Connection = {
  bridge: "https://b.local",
  credential: "cred",
  connectionId: "c",
  name: "app",
  permissions: ["read", "confirm"],
};

const waiting: Completion = {
  id: 11,
  task_id: 3,
  task_title: "Run 5k",
  completed_at: "2026-12-02T09:00:00Z",
  points: 30,
  credit_state: "unverified",
  source: "rest",
  verdict: "needs_owner",
  rationale: "no evidence was offered",
};

afterEach(() => vi.unstubAllGlobals());

it("lets the owner confirm a check-in that waits for them", async () => {
  const fetchMock = vi.fn(
    async () =>
      new Response(JSON.stringify({ completion_id: 11, verdict: "accepted", credit_state: "self_verified" })),
  );
  vi.stubGlobal("fetch", fetchMock);
  const onConfirmed = vi.fn();
  render(<History conn={conn} completions={[waiting]} queued={[]} canConfirm onConfirmed={onConfirmed} />);
  expect(screen.getByText("Needs you")).toBeInTheDocument();
  expect(screen.getByText(/no evidence was offered/)).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Confirm Run 5k" }));
  expect(onConfirmed).toHaveBeenCalledWith(
    expect.objectContaining({ id: 11, credit_state: "self_verified" }),
  );
  const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
  expect(url).toBe("https://b.local/api/completions/11/confirm");
  expect((init.headers as Record<string, string>)["Idempotency-Key"]).toMatch(/^app:/);
});

it("offers no confirm without the permission, and labels settled credit", () => {
  render(
    <History
      conn={conn}
      completions={[
        waiting,
        { ...waiting, id: 12, task_title: "Read", credit_state: "verified", verdict: "accepted" },
      ]}
      queued={[]}
      canConfirm={false}
      onConfirmed={() => {}}
    />,
  );
  expect(screen.queryByRole("button", { name: /Confirm/ })).toBeNull();
  expect(screen.getByText("Verified")).toBeInTheDocument();
});

it("says when the bridge is too old for history", () => {
  render(<History conn={conn} completions="unsupported" queued={[]} canConfirm onConfirmed={() => {}} />);
  expect(screen.getByText(/newer bridge/)).toBeInTheDocument();
});
