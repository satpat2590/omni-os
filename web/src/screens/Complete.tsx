import { ArrowLeft, CheckCircle2 } from "lucide-react";
import { type FormEvent, useState } from "react";
import type { Connection, Task } from "../api/client";
import { type CheckInResult, checkIn } from "../store/queue";
import { domainPalette } from "../theme/domains";

interface Props {
  conn: Connection;
  task: Task;
  onDone: (result: CheckInResult) => void;
  onCancel: () => void;
}

const QUALITY_HINTS: Record<number, string> = {
  1: "Light",
  2: "Steady",
  3: "Solid",
  4: "Strong",
  5: "Peak",
};

export function Complete({ conn, task, onDone, onCancel }: Props) {
  const [notes, setNotes] = useState("");
  const [quality, setQuality] = useState<number | undefined>(undefined);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const firstPath = task.soul_tree_paths?.[0];
  const category = firstPath?.category ?? task.category;
  const palette = category ? domainPalette(category) : null;

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      onDone(await checkIn(conn, task, notes.trim(), quality));
    } catch (failure) {
      setError((failure as Error).message);
      setBusy(false);
    }
  }

  return (
    <section aria-labelledby="complete-title" className="mx-auto max-w-2xl px-4 py-6 pb-24 sm:px-6 md:pb-12">
      <div className="mb-5 flex items-start gap-3">
        <button
          type="button"
          className="sanctuary-btn-ghost mt-0.5 px-2.5 py-1.5 text-xs"
          onClick={onCancel}
          aria-label="Back"
        >
          <ArrowLeft className="h-4 w-4" />
        </button>
        <div className="min-w-0 space-y-1.5">
          <p className="sanctuary-section-label">Check-in</p>
          <h1
            id="complete-title"
            className="font-display break-words text-2xl font-semibold tracking-tight sm:text-3xl"
          >
            Complete “{task.title}”
          </h1>
          {palette && task.kind !== "errand" && (
            <span
              className="sanctuary-pill"
              style={{
                background: `rgba(${palette.rgb[0]}, ${palette.rgb[1]}, ${palette.rgb[2]}, 0.14)`,
                borderColor: `rgba(${palette.rgb[0]}, ${palette.rgb[1]}, ${palette.rgb[2]}, 0.32)`,
                color: "var(--ink-primary)",
              }}
            >
              <span
                className="h-2 w-2 rounded-full"
                style={{ backgroundColor: palette.base }}
                aria-hidden="true"
              />
              {firstPath?.path?.length ? `${palette.label} → ${firstPath.path.join(" → ")}` : palette.label}
            </span>
          )}
        </div>
      </div>

      <form onSubmit={submit} className="sanctuary-glass space-y-5 rounded-2xl p-5 sm:p-7">
        <label className="block space-y-1.5 text-sm font-medium" style={{ color: "var(--ink-secondary)" }}>
          <span>Notes</span>
          <textarea
            className="sanctuary-input resize-y"
            name="notes"
            value={notes}
            onChange={(e) => setNotes(e.target.value)}
            rows={3}
            maxLength={2000}
            placeholder="What did you do? (optional)"
          />
        </label>

        <fieldset
          className="space-y-3 rounded-xl p-4"
          style={{
            background: "var(--surface-2)",
            border: "1px solid var(--border-subtle)",
          }}
        >
          <legend
            className="px-1 text-xs font-semibold uppercase tracking-wider"
            style={{ color: "var(--ink-secondary)" }}
          >
            How did it go? (optional)
          </legend>
          <div className="grid grid-cols-5 gap-2">
            {[1, 2, 3, 4, 5].map((n) => {
              const selected = quality === n;
              return (
                <label
                  key={n}
                  className="relative flex cursor-pointer flex-col items-center justify-center rounded-xl px-2 py-2.5 text-center transition-all"
                  style={{
                    background: selected ? "var(--accent-emerald-soft)" : "var(--surface-1)",
                    border: `1px solid ${selected ? "var(--accent-emerald)" : "var(--border-subtle)"}`,
                    color: selected ? "var(--ink-primary)" : "var(--ink-secondary)",
                    boxShadow: selected ? "0 0 18px -6px var(--accent-emerald)" : undefined,
                  }}
                >
                  <input
                    type="radio"
                    name="quality"
                    value={n}
                    checked={selected}
                    onChange={() => setQuality(n)}
                    className="absolute inset-0 m-0 h-full w-full cursor-pointer opacity-0"
                  />
                  <span className="font-mono-num text-base font-semibold">{n}</span>
                  <span
                    className="mt-0.5 text-[10px]"
                    style={{ color: "var(--ink-muted)" }}
                    aria-hidden="true"
                  >
                    {QUALITY_HINTS[n]}
                  </span>
                </label>
              );
            })}
          </div>
        </fieldset>

        {error && (
          <p
            role="alert"
            className="rounded-xl px-3.5 py-2.5 text-sm"
            style={{
              background: "var(--accent-rose-soft)",
              border: "1px solid color-mix(in srgb, var(--accent-rose) 38%, transparent)",
              color: "var(--accent-rose)",
            }}
          >
            {error}
          </p>
        )}

        <div className="flex flex-wrap items-center gap-2.5 pt-1">
          <button type="submit" className="sanctuary-btn-primary" disabled={busy}>
            <CheckCircle2 className="h-4 w-4" />
            {busy ? "Saving…" : "Check in"}
          </button>
          <button type="button" className="sanctuary-btn-ghost" onClick={onCancel}>
            Cancel
          </button>
        </div>
      </form>
    </section>
  );
}
