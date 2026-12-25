import { CalendarPlus, Copy } from "lucide-react";
import { type FormEvent, useState } from "react";
import { api, type Connection } from "../api/client";

/** Create the private link another calendar app subscribes to. The bridge shows it only once. */
export function CalendarFeed({ conn, onCreated }: { conn: Connection; onCreated: () => void }) {
  const [name, setName] = useState("");
  const [url, setUrl] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [copied, setCopied] = useState(false);

  async function create(event: FormEvent) {
    event.preventDefault();
    if (!name.trim()) return;
    setBusy(true);
    setError(null);
    setCopied(false);
    try {
      setUrl((await api.createCalendarFeed(conn, name.trim())).url);
      setName("");
      onCreated();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function copy() {
    if (!url) return;
    try {
      await navigator.clipboard.writeText(url);
      setCopied(true);
    } catch {
      setError("Couldn't copy. Select the link and copy it yourself.");
    }
  }

  return (
    <section aria-labelledby="calendar-feed-heading" className="space-y-4">
      <div className="space-y-1">
        <div className="flex items-center gap-2">
          <CalendarPlus className="h-4 w-4" style={{ color: "var(--lime)" }} aria-hidden="true" />
          <h2 id="calendar-feed-heading" className="font-display text-xl font-semibold">
            Your Dharma in other calendars
          </h2>
        </div>
        <p className="text-sm" style={{ color: "var(--ink-secondary)" }}>
          Create a private link, then subscribe to it from Apple Calendar, Google Calendar or Outlook. Changes
          in Dharma appear there when the app next refreshes, which can take hours in Google.
        </p>
      </div>
      <div className="sanctuary-card space-y-4 p-5">
        <form onSubmit={create} className="flex flex-wrap items-end gap-3">
          <label className="min-w-0 flex-1 space-y-1 text-sm">
            <span className="block">Calendar app</span>
            <input
              className="sanctuary-input w-full"
              value={name}
              maxLength={80}
              placeholder="Apple Calendar"
              onChange={(event) => setName(event.target.value)}
            />
          </label>
          <button type="submit" className="sanctuary-btn-primary" disabled={busy || !name.trim()}>
            {busy ? "Creating…" : "Create link"}
          </button>
        </form>
        {error && (
          <p role="alert" className="text-sm" style={{ color: "var(--accent-rose)" }}>
            {error}
          </p>
        )}
        {url && (
          <div className="space-y-3 text-sm">
            <label className="block space-y-1">
              <span className="block">Private link (shown once)</span>
              <input
                className="sanctuary-input w-full font-mono text-xs"
                readOnly
                value={url}
                onFocus={(event) => event.target.select()}
              />
            </label>
            <div className="flex flex-wrap gap-2">
              <button type="button" className="sanctuary-btn-ghost" onClick={copy}>
                <Copy className="h-4 w-4" />
                {copied ? "Copied" : "Copy link"}
              </button>
              <a className="sanctuary-btn-ghost" href={url.replace(/^https?:/, "webcal:")}>
                Open in Apple Calendar
              </a>
            </div>
            <p style={{ color: "var(--ink-secondary)" }}>
              In Google Calendar on the web, choose Other calendars, then From URL. Google can only reach a
              bridge with a public address. Anyone with this link can see your task titles and dates; revoke
              it under Connected Guides &amp; Devices.
            </p>
          </div>
        )}
      </div>
    </section>
  );
}
