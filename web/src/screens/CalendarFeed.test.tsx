import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import type { Connection } from "../api/client";
import { CalendarFeed } from "./CalendarFeed";

const conn = {
  bridge: "https://bridge.example.test",
  credential: "c",
  name: "app",
  permissions: ["read", "manage", "confirm"],
} as Connection;

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it("creates a link once and offers it to Apple Calendar", async () => {
  const url = "https://bridge.example.test/api/calendar.ics?key=k";
  const fetched = vi.fn(async () => new Response(JSON.stringify({ id: "f", url }), { status: 201 }));
  vi.stubGlobal("fetch", fetched);
  const onCreated = vi.fn();
  render(<CalendarFeed conn={conn} onCreated={onCreated} />);
  await userEvent.type(screen.getByLabelText("Calendar app"), "Phone");
  await userEvent.click(screen.getByRole("button", { name: "Create link" }));
  expect(await screen.findByDisplayValue(url)).toBeTruthy();
  expect(screen.getByRole("link", { name: "Open in Apple Calendar" }).getAttribute("href")).toBe(
    "webcal://bridge.example.test/api/calendar.ics?key=k",
  );
  expect(onCreated).toHaveBeenCalledOnce();
});
