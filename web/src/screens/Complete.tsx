import { type FormEvent, useState } from "react";
import type { Connection, Task } from "../api/client";
import { type CheckInResult, checkIn } from "../store/queue";

interface Props {
  conn: Connection;
  task: Task;
  onDone: (result: CheckInResult) => void;
  onCancel: () => void;
}

export function Complete({ conn, task, onDone, onCancel }: Props) {
  const [notes, setNotes] = useState("");
  const [quality, setQuality] = useState<number | undefined>(undefined);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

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
    <section aria-labelledby="complete-title">
      <h1 id="complete-title">Complete “{task.title}”</h1>
      <form onSubmit={submit} className="card stack">
        <label>
          Notes
          <textarea
            name="notes"
            value={notes}
            onChange={(e) => setNotes(e.target.value)}
            rows={3}
            maxLength={2000}
            placeholder="What did you do? (optional)"
          />
        </label>
        <fieldset>
          <legend>How did it go? (optional)</legend>
          <div className="row">
            {[1, 2, 3, 4, 5].map((n) => (
              <label key={n} className="chip">
                <input
                  type="radio"
                  name="quality"
                  value={n}
                  checked={quality === n}
                  onChange={() => setQuality(n)}
                />
                {n}
              </label>
            ))}
          </div>
        </fieldset>
        {error && (
          <p role="alert" className="error">
            {error}
          </p>
        )}
        <div className="row">
          <button type="submit" disabled={busy}>
            {busy ? "Saving…" : "Check in"}
          </button>
          <button type="button" className="quiet" onClick={onCancel}>
            Cancel
          </button>
        </div>
      </form>
    </section>
  );
}
