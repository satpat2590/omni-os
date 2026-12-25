import { ArrowLeft, Search, Sparkles, X } from "lucide-react";
import { type FormEvent, useEffect, useMemo, useRef, useState } from "react";
import {
  api,
  type Connection,
  type NewTask,
  newRequestId,
  Offline,
  type Suggestion,
  type Tag,
  type Task,
  type TaskFields,
} from "../api/client";
import { dateKey, localZone } from "../tasks";
import { domainPalette } from "../theme/domains";

type KindChoice = "auto" | "task" | "routine" | "errand";

interface Props {
  conn: Connection;
  task?: Task;
  defaultDay?: string;
  onSaved: (task: Task) => void;
  onCancel: () => void;
}

export interface Picked {
  tagId: number;
  label: string;
}

export function tagLabel(tag: Pick<Tag, "category" | "path">) {
  const cat = tag.category ? tag.category.charAt(0).toUpperCase() + tag.category.slice(1) : "";
  return [cat, ...tag.path].filter(Boolean).join(" → ");
}

/** Optional: file the task under a Soul Tree path. Without a pick, Atma classifies it itself. */
export function SoulTreePicker({
  conn,
  title,
  value,
  onChange,
  legend = "Soul Tree path (optional)",
  emptyHint = "Leave empty and Atma files it for you.",
}: {
  conn: Connection;
  title: string;
  value: Picked | null;
  onChange: (picked: Picked | null) => void;
  legend?: string;
  emptyHint?: string;
}) {
  const [tags, setTags] = useState<Tag[] | null>(null);
  const [query, setQuery] = useState("");
  const [suggestions, setSuggestions] = useState<Suggestion[] | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [suggesting, setSuggesting] = useState(false);

  useEffect(() => {
    let live = true;
    api.listTags(conn).then(
      (all) => live && setTags(all),
      () => live && setTags([]), // offline: suggestions and search wait for the bridge
    );
    return () => {
      live = false;
    };
  }, [conn]);

  async function suggest() {
    setNote(null);
    setSuggesting(true);
    try {
      const preview = await api.preview(conn, title);
      setSuggestions(preview.suggestions);
      if (preview.suggestions.length === 0) setNote("No suggestions for this title.");
    } catch (error) {
      setNote(error instanceof Offline ? "Suggestions need the bridge." : (error as Error).message);
    } finally {
      setSuggesting(false);
    }
  }

  const indexedTags = useMemo(() => {
    if (!Array.isArray(tags)) return [];
    return tags.map((tag) => {
      const label = tagLabel(tag);
      return { tag, label, labelLower: label.toLowerCase() };
    });
  }, [tags]);

  const matches = useMemo(() => {
    const needle = query.trim().toLowerCase();
    if (!needle || indexedTags.length === 0) return [];
    const tokens = needle.split(/\s+/).filter(Boolean);
    const found: Array<{ tag: Tag; label: string }> = [];
    for (const entry of indexedTags) {
      let ok = true;
      for (const tok of tokens) {
        if (!entry.labelLower.includes(tok)) {
          ok = false;
          break;
        }
      }
      if (ok) {
        found.push({ tag: entry.tag, label: entry.label });
        if (found.length >= 12) break;
      }
    }
    return found;
  }, [indexedTags, query]);

  return (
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
        {legend}
      </legend>

      {value ? (
        <div className="flex flex-wrap items-center gap-2">
          <span
            className="sanctuary-pill"
            style={{
              background: "var(--accent-emerald-soft)",
              borderColor: "color-mix(in srgb, var(--accent-emerald) 40%, transparent)",
              color: "var(--ink-primary)",
            }}
          >
            {value.label}
          </span>
          <button
            type="button"
            className="sanctuary-btn-ghost px-2.5 py-1 text-xs"
            onClick={() => onChange(null)}
          >
            <X className="h-3 w-3" />
            Clear
          </button>
        </div>
      ) : (
        <p className="text-xs leading-relaxed" style={{ color: "var(--ink-muted)" }}>
          {emptyHint}
        </p>
      )}

      <div>
        <button
          type="button"
          className="sanctuary-btn-ghost px-3 py-1.5 text-xs"
          onClick={suggest}
          disabled={!title.trim() || suggesting}
        >
          <Sparkles className="h-3.5 w-3.5" style={{ color: "var(--accent-emerald)" }} />
          {suggesting ? "Suggesting…" : "Suggest from title"}
        </button>
      </div>

      {suggestions && suggestions.length > 0 && (
        <ul className="space-y-1.5" aria-label="Suggestions">
          {suggestions.map((s) => {
            const label = s.label ?? [s.category, ...s.path].join(" → ");
            const palette = domainPalette(s.category);
            return (
              <li key={label}>
                <button
                  type="button"
                  className="flex w-full items-center justify-between gap-2 rounded-lg px-3 py-2 text-left text-xs transition-colors"
                  style={{
                    background: "var(--surface-1)",
                    border: "1px solid var(--border-subtle)",
                    color: "var(--ink-primary)",
                  }}
                  disabled={s.tag_id == null}
                  title={s.tag_id == null ? "Not in your Soul Tree yet" : undefined}
                  onClick={() => s.tag_id != null && onChange({ tagId: s.tag_id, label })}
                >
                  <span className="inline-flex min-w-0 items-center gap-2">
                    <span
                      className="h-2 w-2 shrink-0 rounded-full"
                      style={{ backgroundColor: palette.base }}
                      aria-hidden="true"
                    />
                    <span className="truncate">{label}</span>
                  </span>
                  <span className="font-mono-num shrink-0" style={{ color: "var(--ink-muted)" }}>
                    {Math.round(s.confidence * 100)}%
                  </span>
                </button>
              </li>
            );
          })}
        </ul>
      )}

      {Array.isArray(tags) && tags.length > 0 && (
        <label className="block space-y-1.5 text-xs font-medium" style={{ color: "var(--ink-secondary)" }}>
          <span>Search your tree</span>
          <div className="relative">
            <Search
              className="pointer-events-none absolute top-1/2 left-3 h-3.5 w-3.5 -translate-y-1/2"
              style={{ color: "var(--ink-muted)" }}
            />
            <input
              className="sanctuary-input pl-8 text-sm"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="e.g. algebra"
            />
          </div>
        </label>
      )}

      {matches.length > 0 && (
        <ul className="max-h-48 space-y-1 overflow-y-auto" aria-label="Matching paths">
          {matches.map(({ tag, label }) => {
            const palette = domainPalette(tag.category);
            return (
              <li key={tag.id}>
                <button
                  type="button"
                  className="flex w-full items-center gap-2 rounded-lg px-3 py-1.5 text-left text-xs transition-colors hover:opacity-95"
                  style={{
                    background: "var(--surface-1)",
                    border: "1px solid var(--border-subtle)",
                    color: "var(--ink-primary)",
                  }}
                  onClick={() => onChange({ tagId: tag.id, label })}
                >
                  <span
                    className="h-2 w-2 shrink-0 rounded-full"
                    style={{ backgroundColor: palette.base }}
                    aria-hidden="true"
                  />
                  <span>{label}</span>
                </button>
              </li>
            );
          })}
        </ul>
      )}

      {note && (
        <p className="text-xs" style={{ color: "var(--ink-muted)" }}>
          {note}
        </p>
      )}
    </fieldset>
  );
}

export function TaskForm({ conn, task, defaultDay, onSaved, onCancel }: Props) {
  const editing = Boolean(task);
  const [title, setTitle] = useState(task?.title ?? "");
  const [description, setDescription] = useState(task?.description ?? "");
  const [kind, setKind] = useState<KindChoice>(task?.kind ?? "auto");
  const initial = task?.routine;
  const legacy = Boolean(task?.is_recurring && !initial);
  const [replaceLegacy, setReplaceLegacy] = useState(false);
  const keepLegacy = legacy && !replaceLegacy && kind === task?.kind;
  const [repeat, setRepeat] = useState<"interval" | "weekly">(initial?.kind ?? "weekly");
  const [repeatingErrand, setRepeatingErrand] = useState(Boolean(initial));
  const repeats = kind === "routine" || (kind === "errand" && repeatingErrand);
  const [count, setCount] = useState(initial?.count ?? 3);
  const due = task?.due_date ? new Date(task.due_date) : null;
  const originalDay = initial?.starts_on ?? task?.scheduled_on ?? (due && !initial ? dateKey(due) : "");
  const originalTime = due && !initial && !task?.scheduled_on ? due.toTimeString().slice(0, 5) : "";
  const [day, setDay] = useState(defaultDay ?? originalDay);
  const [until, setUntil] = useState(initial?.ends_on ?? "");
  const [time, setTime] = useState(originalTime);
  const [picked, setPicked] = useState<Picked | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // One request id per distinct submission: a retry of the same form reuses it, an edited form gets a new one.
  const attempt = useRef<{ key: string; body: string } | null>(null);

  function keyFor(body: unknown) {
    const text = JSON.stringify(body);
    if (!attempt.current || attempt.current.body !== text)
      attempt.current = { key: newRequestId(), body: text };
    return attempt.current.key;
  }

  function routine() {
    return {
      kind: repeat,
      count,
      timezone: initial?.timezone ?? localZone(),
      ...(day && { starts_on: day }),
      ...(until && { ends_on: until }),
    };
  }

  function schedule(fields: NewTask | TaskFields) {
    if (keepLegacy) return;
    if (repeats) {
      if (
        !initial ||
        initial.kind !== repeat ||
        initial.count !== count ||
        day !== originalDay ||
        until !== (initial.ends_on ?? "")
      )
        fields.routine = routine();
      if (!initial && task?.scheduled_on) fields.scheduled_on = null;
      if (!initial && task?.due_date) fields.due_date = null;
      return;
    }
    if (initial || legacy) fields.routine = null;
    if (!initial && day === originalDay && time === originalTime) return;
    if (day && time) {
      const at = new Date(`${day}T${time}`);
      if (dateKey(at) !== day || at.toTimeString().slice(0, 5) !== time)
        throw new Error("Choose a valid local time.");
      fields.due_date = at.toISOString();
      if (task?.scheduled_on) fields.scheduled_on = null;
    } else {
      if (day || task?.scheduled_on) fields.scheduled_on = day || null;
      if (task?.due_date) fields.due_date = null;
    }
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      if (task) {
        const fields: TaskFields = {};
        if (title.trim() !== task.title) fields.title = title.trim();
        if ((description || null) !== (task.description ?? null)) fields.description = description || null;
        if (kind !== "auto" && kind !== task.kind) fields.kind = kind;
        schedule(fields);
        if (picked) fields.tag_id = picked.tagId;
        if (Object.keys(fields).length === 0) return onCancel();
        onSaved(await api.updateTask(conn, task.id, fields, keyFor(fields)));
      } else {
        const body: NewTask = { title: title.trim() };
        if (description.trim()) body.description = description.trim();
        if (kind !== "auto") body.kind = kind;
        schedule(body);
        if (picked && kind !== "errand") body.tag_id = picked.tagId;
        onSaved(await api.createTask(conn, body, keyFor(body)));
      }
    } catch (failure) {
      setError(
        failure instanceof Offline
          ? "You're offline. Adding and editing tasks need the bridge."
          : (failure as Error).message,
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <section aria-labelledby="form-title" className="mx-auto max-w-2xl px-4 py-6 pb-24 sm:px-6 md:pb-12">
      <div className="mb-5 flex items-center gap-3">
        <button
          type="button"
          className="sanctuary-btn-ghost px-2.5 py-1.5 text-xs"
          onClick={onCancel}
          aria-label="Back"
        >
          <ArrowLeft className="h-4 w-4" />
        </button>
        <div>
          <p className="sanctuary-section-label">{editing ? "Refine practice" : "New practice"}</p>
          <h1 id="form-title" className="font-display text-2xl font-semibold tracking-tight sm:text-3xl">
            {editing ? "Edit task" : "Add a task"}
          </h1>
        </div>
      </div>

      <form onSubmit={submit} className="sanctuary-glass space-y-5 rounded-2xl p-5 sm:p-7">
        <label className="block space-y-1.5 text-sm font-medium" style={{ color: "var(--ink-secondary)" }}>
          <span>Title</span>
          <input
            className="sanctuary-input"
            name="title"
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            maxLength={255}
            placeholder="e.g. Run 5k, Meditate 15m, Practice piano"
            required
          />
        </label>

        <label className="block space-y-1.5 text-sm font-medium" style={{ color: "var(--ink-secondary)" }}>
          <span>Details</span>
          <textarea
            className="sanctuary-input resize-y"
            name="description"
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            rows={2}
            placeholder="Optional context or intentions"
          />
        </label>

        <div className="grid gap-4 sm:grid-cols-2">
          <label className="block space-y-1.5 text-sm font-medium" style={{ color: "var(--ink-secondary)" }}>
            <span>Kind</span>
            <select
              className="sanctuary-input"
              name="kind"
              value={kind}
              onChange={(e) => setKind(e.target.value as KindChoice)}
            >
              {!editing && <option value="auto">Let Atma decide</option>}
              <option value="task">Task (grows your Soul Tree)</option>
              <option value="routine">Routine (repeats)</option>
              <option value="errand">Errand (no Soul Tree, no points)</option>
            </select>
          </label>

          {kind === "errand" && !keepLegacy && (
            <label className="flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={repeatingErrand}
                onChange={(e) => setRepeatingErrand(e.target.checked)}
              />
              Repeat this errand
            </label>
          )}
        </div>
        {keepLegacy ? (
          <button
            type="button"
            className="sanctuary-btn-ghost px-3 py-2 text-sm"
            onClick={() => setReplaceLegacy(true)}
          >
            Replace existing repeat schedule
          </button>
        ) : (
          <fieldset className="grid grid-cols-1 gap-4 sm:grid-cols-2 text-sm">
            <legend className="studio-cap mb-3">Calendar</legend>
            {repeats && (
              <>
                <label>
                  Repeat
                  <select
                    className="sanctuary-input mt-1"
                    value={repeat}
                    onChange={(e) => {
                      setRepeat(e.target.value as "weekly" | "interval");
                      setCount(e.target.value === "weekly" ? 3 : 1);
                    }}
                  >
                    <option value="interval">Every day or every few days</option>
                    <option value="weekly">Weekly target</option>
                  </select>
                </label>
                <label>
                  {repeat === "weekly" ? "Times per week" : "Days between repeats"}
                  <input
                    className="sanctuary-input mt-1"
                    type="number"
                    required
                    min={1}
                    max={repeat === "weekly" ? 7 : 365}
                    value={count || ""}
                    onChange={(e) => setCount(Number(e.target.value))}
                  />
                </label>
              </>
            )}
            <label>
              {repeats ? "Starts on" : "Date (optional)"}
              <input
                type="date"
                className="sanctuary-input mt-1"
                value={day}
                onChange={(e) => {
                  setDay(e.target.value);
                  if (!e.target.value) setTime("");
                }}
              />
            </label>
            {repeats ? (
              <label>
                Ends on (optional)
                <input
                  type="date"
                  min={day}
                  className="sanctuary-input mt-1"
                  value={until}
                  onChange={(e) => setUntil(e.target.value)}
                />
              </label>
            ) : (
              <label>
                Due time (optional)
                <input
                  type="time"
                  className="sanctuary-input mt-1"
                  disabled={!day}
                  value={time}
                  onChange={(e) => setTime(e.target.value)}
                />
              </label>
            )}
            <p className="text-xs sm:col-span-2" style={{ color: "var(--ink-muted)" }}>
              {repeats
                ? repeat === "weekly" && count < 7
                  ? "Flexible goals appear once per week, with no assigned days."
                  : "Repeats on the calendar without reserving a time."
                : "Leave the time blank for an anytime item."}
            </p>
          </fieldset>
        )}

        {kind !== "errand" && (
          <SoulTreePicker conn={conn} title={title} value={picked} onChange={setPicked} />
        )}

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
          <button type="submit" className="sanctuary-btn-primary" disabled={busy || !title.trim()}>
            {busy ? "Saving…" : editing ? "Save changes" : "Add task"}
          </button>
          <button type="button" className="sanctuary-btn-ghost" onClick={onCancel}>
            Cancel
          </button>
        </div>
      </form>
    </section>
  );
}
