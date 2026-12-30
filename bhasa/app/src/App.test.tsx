import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "./App";
import { saveStandaloneConnection } from "./lib/session";
import { clearBhasaStorage } from "./lib/storage";

describe("Bhasa App", () => {
  beforeEach(async () => {
    await clearBhasaStorage();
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

  it("renders pack list and deep-linked pack detail when connected", async () => {
    await saveStandaloneConnection({
      bridge: "https://host.example",
      credential: "tok-1",
      connectionId: "conn-1",
      name: "Bhasa PWA",
      permissions: ["read"],
      auth: "bearer",
      source: "bhasa",
    });

    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        if (url.endsWith("/api/bhasa/packs")) {
          return new Response(
            JSON.stringify([
              {
                pack_id: "ja",
                locale: "ja",
                version: "1.1.0",
                title: "Japanese Starter Pack",
                content_hash: "sha256:abc",
                item_count: 42,
              },
              {
                pack_id: "hi",
                locale: "hi",
                version: "1.1.0",
                title: "Hindi Starter Pack",
                content_hash: "sha256:def",
                item_count: 30,
              },
            ]),
            { status: 200 },
          );
        }
        return new Response(
          JSON.stringify({
            owner_id: "1",
            pack_id: null,
            known_item_ids: ["hira.a"],
            due_count: 3,
            exam_readiness_hint: [
              {
                pack_id: "ja",
                level: "n5",
                total_items: 36,
                stable_items: 1,
                readiness_pct: 2.8,
                ready_for_atma_exam: false,
                note: "Keep practicing due items; Atma Level Exams remain the verified stage gate.",
              },
            ],
          }),
          { status: 200 },
        );
      }),
    );

    window.location.hash = "#/packs/ja";
    render(<App />);
    expect(await screen.findByRole("heading", { name: "Japanese Starter Pack" })).toBeInTheDocument();
    expect(screen.getByText(/Atma Level Exams remain the verified stage gate/i)).toBeInTheDocument();

    const user = userEvent.setup();
    await user.click(screen.getByRole("link", { name: /all packs/i }));
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: "Language Packs" })).toBeInTheDocument();
    });
    expect(screen.getByText("Hindi Starter Pack")).toBeInTheDocument();
  });

  it("allows pairing a standalone host and loading packs", async () => {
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
                version: "1.1.0",
                title: "Japanese Starter Pack",
                content_hash: "sha256:abc",
                item_count: 42,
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

    expect(await screen.findByText("Japanese Starter Pack")).toBeInTheDocument();
  });
});

it("keeps unpaired study on this device across restarts", async () => {
  await clearBhasaStorage();
  window.history.replaceState({}, "", "/");
  const user = userEvent.setup();
  const view = render(<App />);
  await user.click(await screen.findByText("Offline starter practice"));
  await user.click(screen.getByText("Offline · Hindi Starter Pack"));
  await user.type(await screen.findByRole("textbox", { name: /पानी/ }), "water{Enter}");
  await screen.findByText(/1 pending/);
  view.unmount();
  render(<App />);
  expect(await screen.findByText(/1 pending/)).toHaveTextContent("Local only");
});
