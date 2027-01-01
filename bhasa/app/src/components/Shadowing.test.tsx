import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { Shadowing } from "./Shadowing";

afterEach(() => {
  vi.unstubAllGlobals();
});

it("plays spoken phrase, plots pitch contour, and saves listening meaning confirmation", async () => {
  const user = userEvent.setup();
  const onSaved = vi.fn();
  const conn = {
    bridge: "https://host.example",
    connectionId: "one",
    credential: "tok",
    name: "Desktop",
    permissions: ["read", "confirm"],
    source: "bhasa" as const,
  };
  const playMock = vi.fn(async () => undefined);
  vi.stubGlobal(
    "Audio",
    class {
      playbackRate = 1;
      currentTime = 0;
      src = "";
      play = playMock;
      pause = vi.fn();
      hasAttribute = () => false;
      removeAttribute = vi.fn();
    },
  );
  vi.stubGlobal("URL", {
    ...URL,
    createObjectURL: () => "blob:mock",
    revokeObjectURL: vi.fn(),
  });

  const fetcher = vi.fn(async (url: string, init?: RequestInit) => {
    if (url.endsWith("/api/bhasa/packs/ja")) {
      return Response.json({
        items: [
          {
            item_id: "audio.ohayou",
            kind: "audio",
            asset_url: "/api/bhasa/packs/ja/assets/audio/ohayou.wav",
            payload: {
              text: "おはようございます",
              reading: "おはようございます",
              translation: "Good morning (polite)",
              duration_ms: 1285,
              pitch_contour: [0.3, 0.7, 0.7, 0.8, 0.4],
              accepted: ["good morning"],
            },
          },
        ],
      });
    }
    if (url.includes("/assets/")) {
      return new Response(new Blob(["wav"]), { status: 200 });
    }
    if (url.endsWith("/api/bhasa/sessions") && init?.method === "POST") {
      return Response.json({
        correct_count: 1,
        results: [{ item_id: "audio.ohayou", correct: true, expected: "good morning" }],
      });
    }
    return Response.json({});
  });
  vi.stubGlobal("fetch", fetcher);

  render(<Shadowing conn={conn} pack="ja" dharmaTaskId={104} onSaved={onSaved} autoOpen />);
  expect(await screen.findByLabelText("What did you hear?")).toBeVisible();
  expect(screen.queryByText("Good morning (polite)")).toBeNull();
  expect(screen.queryByText("おはようございます")).toBeNull();

  await user.click(screen.getByRole("button", { name: "Play spoken phrase" }));
  expect(playMock).toHaveBeenCalledOnce();

  const meaningInput = screen.getByLabelText("What did you hear?");
  await user.type(meaningInput, "good morning");
  await user.click(screen.getByRole("button", { name: "Confirm heard" }));

  expect(await screen.findByText(/Listening check saved!/)).toBeVisible();
  expect(await screen.findByLabelText("Pitch contour comparison chart")).toBeVisible();
  expect(screen.getByText(/Good morning \(polite\)/)).toBeVisible();
  expect(onSaved).toHaveBeenCalledOnce();
  const postCall = fetcher.mock.calls.find((c) => String(c[0]).endsWith("/api/bhasa/sessions"));
  expect(JSON.parse(String(postCall?.[1]?.body))).toMatchObject({
    pack_id: "ja",
    modality: "listening",
    dharma_task_id: 104,
    attempts: [{ item_id: "audio.ohayou", response: "good morning" }],
  });
});
