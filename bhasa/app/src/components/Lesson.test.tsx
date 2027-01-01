import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { LOCAL_CONNECTION } from "../lib/api";
import { Lesson } from "./Lesson";

const conn = {
  bridge: "https://host.example",
  connectionId: "one",
  credential: "test",
  name: "Device",
  permissions: ["confirm"],
  source: "bhasa" as const,
};
afterEach(() => {
  localStorage.clear();
  vi.unstubAllGlobals();
});
it.each([
  ["ja", "水", "みず"],
  ["hi", "पानी", "paani"],
])("resumes %s without submitting composition or duplicating saves", async (pack, written, reading) => {
  const user = userEvent.setup();
  const queue = [
    { kind: "vocab", item_id: "water", item: { payload: { written, reading } } },
    {
      kind: "morphology",
      item_id: "form",
      item: { payload: {} },
      drill_preview: { form_id: "past", prompt: "Past form" },
    },
  ];
  const fetcher = vi
    .fn()
    .mockResolvedValueOnce(Response.json({ queue }))
    .mockRejectedValueOnce(new Error())
    .mockResolvedValueOnce(
      Response.json({
        correct_count: 1,
        results: [
          { item_id: "water", correct: true, due_at: "2027-01-01T00:00:00Z" },
          { item_id: "form", correct: false, expected: "answer" },
        ],
      }),
    );
  vi.stubGlobal("fetch", fetcher);
  const onSaved = vi.fn();
  const ui = <Lesson conn={conn} pack={pack} onSaved={onSaved} />;
  const view = render(ui);
  await user.click(screen.getByText("Start lesson"));
  expect(await screen.findByText(written)).toBeVisible();
  await user.click(screen.getByText("Hint"));
  expect(screen.getByText(reading)).toBeVisible();
  const field = screen.getByRole("textbox");
  fireEvent.compositionStart(field);
  await user.type(field, "water{Enter}");
  expect(screen.getByText(written)).toBeVisible();
  fireEvent.compositionEnd(field);
  await user.keyboard("{Enter}");
  expect(await screen.findByRole("button", { name: "Continue →" })).toBeVisible();
  await user.keyboard("{Enter}");
  expect(screen.getByText("Past form")).toBeVisible();
  await user.keyboard("wrong{Enter}");
  expect(await screen.findByRole("button", { name: "Finish & save →" })).toBeVisible();
  await user.keyboard("{Enter}");
  await screen.findByRole("alert");
  view.unmount();
  render(ui);
  await user.click(screen.getByText("Retry save"));
  expect(await screen.findByText(/Next review/)).toBeVisible();
  expect(onSaved).toHaveBeenCalledOnce();
  const body = fetcher.mock.calls[1]?.[1].body;
  expect(fetcher.mock.calls[2]?.[1].body).toBe(body);
  expect(JSON.parse(body)).toMatchObject({
    session_id: expect.stringMatching(/^bhasa:[a-f0-9]{32}$/),
    pack_id: pack,
    attempts: [
      { hint_used: true, response: "water" },
      { form_id: "past", response: "wrong" },
    ],
  });
});
it("filters other modalities and refreshes an empty queue", async () => {
  const user = userEvent.setup();
  vi.stubGlobal(
    "fetch",
    vi
      .fn()
      .mockResolvedValueOnce(Response.json({ queue: [{ kind: "script", item: { payload: {} } }] }))
      .mockResolvedValueOnce(
        Response.json({
          queue: [{ kind: "cloze", item_id: "gap", item: { payload: { prompt: "Fill ___" } } }],
        }),
      ),
  );
  render(<Lesson conn={conn} pack="ja" onSaved={vi.fn()} />);
  await user.click(screen.getByText("Start lesson"));
  await user.click(await screen.findByText("Check again"));
  expect(await screen.findByText("Fill ___")).toBeVisible();
});

it("links only a chosen active language task to the submission", async () => {
  const user = userEvent.setup();
  const path = [{ path: ["languages", "japanese"] }];
  const fetcher = vi
    .fn()
    .mockResolvedValueOnce(
      Response.json([
        { id: 32, title: "Study", is_active: true, soul_tree_paths: path },
        { id: 33, title: "Archived", is_active: false, soul_tree_paths: path },
      ]),
    )
    .mockResolvedValueOnce(
      Response.json({ queue: [{ kind: "vocab", item_id: "water", item: { payload: { written: "水" } } }] }),
    )
    .mockResolvedValueOnce(Response.json({ correct_count: 1, results: [] }));
  vi.stubGlobal("fetch", fetcher);
  render(<Lesson conn={conn} pack="ja" onSaved={vi.fn()} />);
  await user.click(screen.getByText("Link a Dharma task"));
  await user.selectOptions(await screen.findByRole("combobox"), "32");
  expect(screen.queryByText("Archived")).toBeNull();
  await user.click(screen.getByText("Start lesson"));
  await user.type(await screen.findByRole("textbox"), "water{Enter}");
  await user.click(await screen.findByRole("button", { name: "Finish & save →" }));
  await screen.findByText(/Saved ·/);
  expect(JSON.parse(fetcher.mock.calls[2]?.[1].body).dharma_task_id).toBe(32);
});

it("scopes drill queries to modality=practice and advances via nextStep without looping", async () => {
  const user = userEvent.setup();
  const onContinue = vi.fn();
  const fetcher = vi
    .fn()
    .mockResolvedValueOnce(
      Response.json({
        queue: [
          {
            kind: "script",
            item_id: "hira.a",
            reason: "new",
            item: { payload: { glyph: "あ", accepted: ["a"] } },
          },
        ],
      }),
    )
    .mockResolvedValueOnce(
      Response.json({
        correct_count: 1,
        results: [{ item_id: "hira.a", correct: true, expected: "a", due_at: "2027-01-04T00:00:00Z" }],
      }),
    );
  vi.stubGlobal("fetch", fetcher);

  render(
    <Lesson
      conn={conn}
      pack="ja"
      unit={{ id: "u1", title: "Unit 1 · Vowels", itemIds: ["hira.a"], level: "n5" }}
      nextStep={{ label: "Continue to Unit 2 · Morning →", onContinue }}
      onSaved={vi.fn()}
    />,
  );
  await user.click(screen.getByText("Start lesson"));
  expect(String(fetcher.mock.calls[0]?.[0])).toContain("modality=practice");
  await user.type(await screen.findByRole("textbox"), "a{Enter}");
  expect(await screen.findByText(/✓ Correct · a/)).toBeVisible();
  await user.click(screen.getByRole("button", { name: "Finish & save →" }));
  await screen.findByText(/Saved ·/);

  const nextBtn = screen.getByRole("button", { name: "Continue to Unit 2 · Morning →" });
  await user.click(nextBtn);
  expect(onContinue).toHaveBeenCalledOnce();
});

it("teaches new Devanagari script items with phonetic cue before quizzing", async () => {
  const user = userEvent.setup();
  const fetcher = vi.fn().mockResolvedValueOnce(
    Response.json({
      queue: [
        {
          kind: "script",
          item_id: "deva.a",
          reason: "new",
          item: {
            payload: {
              glyph: "अ",
              reading: "a",
              phonetic_hint: "Short 'a' like the 'u' in 'but' or 'a' in 'about'.",
              example: "अमर (amar — immortal)",
              accepted: ["a", "अ"],
              strokes: ["M 18 32 L 70 52"],
            },
          },
        },
      ],
    }),
  );
  vi.stubGlobal("fetch", fetcher);

  render(<Lesson conn={conn} pack="hi" onSaved={vi.fn()} />);
  await user.click(screen.getByText("Start lesson"));

  // Teach-first card appears before quiz input
  expect(await screen.findByLabelText("Teach-first card")).toBeVisible();
  expect(screen.getByText(/Short 'a' like the 'u' in 'but'/)).toBeVisible();
  expect(screen.getByText(/Example: अमर/)).toBeVisible();
  expect(screen.queryByRole("textbox")).toBeNull();

  await user.click(screen.getByRole("button", { name: "Start quiz →" }));
  expect(await screen.findByRole("textbox")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "Hint" }));
  expect(screen.getByText(/Short 'a' like the 'u' in 'but'/)).toBeVisible();
  expect(screen.queryByText(/1 strokes/)).toBeNull();
});

it("shows segmented progress and immediate inline feedback for correct and wrong answers", async () => {
  const user = userEvent.setup();
  const fetcher = vi
    .fn()
    .mockResolvedValueOnce(
      Response.json({
        queue: [
          {
            kind: "script",
            item_id: "hira.a",
            reason: "review",
            item: { payload: { glyph: "あ", accepted: ["a"] } },
          },
          {
            kind: "script",
            item_id: "hira.ka",
            reason: "review",
            item: { payload: { glyph: "か", accepted: ["ka"] } },
          },
        ],
      }),
    )
    .mockResolvedValueOnce(
      Response.json({
        correct_count: 1,
        results: [
          { item_id: "hira.a", correct: true, expected: "a", due_at: "2027-01-04T00:00:00Z" },
          { item_id: "hira.ka", correct: false, expected: "ka", due_at: "2027-01-02T00:00:00Z" },
        ],
      }),
    );
  vi.stubGlobal("fetch", fetcher);

  render(<Lesson conn={conn} pack="ja" onSaved={vi.fn()} />);
  await user.click(screen.getByText("Start lesson"));

  const progress = await screen.findByRole("progressbar", { name: "Lesson progress" });
  expect(progress).toHaveAttribute("aria-valuemax", "2");

  await user.type(screen.getByRole("textbox"), "a{Enter}");
  expect(await screen.findByText("✓ Correct · a")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "Continue →" }));

  await user.type(await screen.findByRole("textbox"), "sa{Enter}");
  expect(await screen.findByText("Review · Expected: ka")).toBeVisible();
  expect(screen.getByText("Your answer: sa")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "Finish & save →" }));

  expect(await screen.findByText("Saved · 1 of 2 correct")).toBeVisible();
  const postCall = fetcher.mock.calls.find((c) => String(c[0]).endsWith("/api/bhasa/sessions"));
  expect(JSON.parse(String(postCall?.[1]?.body)).attempts).toEqual([
    { item_id: "hira.a", response: "a", hint_used: false },
    { item_id: "hira.ka", response: "sa", hint_used: false },
  ]);
});

it("teaches and grades a grammar form offline", async () => {
  const user = userEvent.setup();
  const unit = { id: "forms", title: "Forms", itemIds: ["morph.taberu"], level: "n5" };
  render(<Lesson conn={LOCAL_CONNECTION} pack="ja" unit={unit} onSaved={vi.fn()} />);
  await user.click(screen.getByText("Start lesson"));
  expect(await screen.findByText("食べる")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "Start quiz →" }));
  expect(screen.getByText("食べる (to eat) -> polite present (-masu)")).toBeVisible();
  await user.type(screen.getByRole("textbox"), "たべます{Enter}");
  expect(await screen.findByText("✓ Correct · たべます")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "Finish & save →" }));
  expect(await screen.findByText("Saved · 1 of 1 correct")).toBeVisible();
});
