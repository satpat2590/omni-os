import { type FormEvent, useEffect, useRef, useState } from "react";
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
import { localZone } from "../tasks";

type KindChoice = "auto" | "task" | "routine" | "errand";

interface Props {
  conn: Connection;
  task?: Task;
  onSaved: (task: Task) => void;
  onCancel: () => void;
}

export interface Picked {
  tagId: number;
  label: string;
}

export function tagLabel(tag: Pick<Tag, "category" | "path">) {
  return [tag.category.charAt(0).toUpperCase() + tag.category.slice(1), ...tag.path].join(" → ");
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
    try {
      const preview = await api.preview(conn, title);
      setSuggestions(preview.suggestions);
      if (preview.suggestions.length === 0) setNote("No suggestions for this title.");
    } catch (error) {
      setNote(error instanceof Offline ? "Suggestions need the bridge." : (error as Error).message);
    }
  }

  const needle = query.trim().toLowerCase();
  const matches =
    Array.isArray(tags) && needle
      ? tags.filter((t) => tagLabel(t).toLowerCase().includes(needle)).slice(0, 12)
      : [];

  return (
    <fieldset className="picker">
      <legend>{legend}</legend>
      {value ? (
        <div className="row">
          <span className="tag">{value.label}</span>
          <button type="button" className="quiet" onClick={() => onChange(null)}>
            Clear
          </button>
        </div>
      ) : (
        <p className="muted">{emptyHint}</p>
      )}
      <div className="row">
        <button type="button" className="quiet" onClick={suggest} disabled={!title.trim()}>
          Suggest from title
        </button>
      </div>
      {suggestions && suggestions.length > 0 && (
        <ul className="choices" aria-label="Suggestions">
          {suggestions.map((s) => {
            const label = s.label ?? [s.category, ...s.path].join(" → ");
            return (
              <li key={label}>
                <button
                  type="button"
                  className="quiet"
                  disabled={s.tag_id == null}
                  title={s.tag_id == null ? "Not in your Soul Tree yet" : undefined}
                  onClick={() => s.tag_id != null && onChange({ tagId: s.tag_id, label })}
                >
                  {label} <span className="muted">{Math.round(s.confidence * 100)}%</span>
                </button>
              </li>
            );
          })}
        </ul>
      )}
      {Array.isArray(tags) && tags.length > 0 && (
        <label>
          Search your tree
          <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="e.g. algebra" />
        </label>
      )}
      {matches.length > 0 && (
        <ul className="choices" aria-label="Matching paths">
          {matches.map((tag) => (
            <li key={tag.id}>
              <button
                type="button"
                className="quiet"
                onClick={() => onChange({ tagId: tag.id, label: tagLabel(tag) })}
              >
                {tagLabel(tag)}
              </button>
            </li>
          ))}
        </ul>
      )}
      {note && <p className="muted">{note}</p>}
    </fieldset>
  );
}

export function TaskForm({ conn, task, onSaved, onCancel }: Props) {
  const editing = Boolean(task);
  const [title, setTitle] = useState(task?.title ?? "");
  const [description, setDescription] = useState(task?.description ?? "");
  const [kind, setKind] = useState<KindChoice>(task?.kind ?? "auto");
  const [perWeek, setPerWeek] = useState<number>(task?.routine?.count ?? 3);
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
    return { kind: "weekly" as const, count: perWeek, timezone: localZone() };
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
        if (kind === "routine" && perWeek !== task.routine?.count) fields.routine = routine();
        if (picked) fields.tag_id = picked.tagId;
        if (Object.keys(fields).length === 0) return onCancel();
        onSaved(await api.updateTask(conn, task.id, fields, keyFor(fields)));
      } else {
        const body: NewTask = { title: title.trim() };
        if (description.trim()) body.description = description.trim();
        if (kind !== "auto") body.kind = kind;
        if (kind === "routine") body.routine = routine();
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
    <section aria-labelledby="form-title">
      <h1 id="form-title">{editing ? "Edit task" : "Add a task"}</h1>
      <form onSubmit={submit} className="card stack">
        <label>
          Title
          <input
            name="title"
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            maxLength={255}
            required
          />
        </label>
        <label>
          Details
          <textarea
            name="description"
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            rows={2}
            placeholder="Optional"
          />
        </label>
        <label>
          Kind
          <select name="kind" value={kind} onChange={(e) => setKind(e.target.value as KindChoice)}>
            {!editing && <option value="auto">Let Atma decide</option>}
            <option value="task">Task (grows your Soul Tree)</option>
            <option value="routine">Routine (repeats each week)</option>
            <option value="errand">Errand (no Soul Tree, no points)</option>
          </select>
        </label>
        {kind === "routine" && (
          <label>
            Times per week
            <input
              name="per-week"
              type="number"
              min={1}
              max={7}
              value={perWeek}
              onChange={(e) => setPerWeek(Number(e.target.value) || 1)}
            />
          </label>
        )}
        {kind !== "errand" && (
          <SoulTreePicker conn={conn} title={title} value={picked} onChange={setPicked} />
        )}
        {error && (
          <p role="alert" className="error">
            {error}
          </p>
        )}
        <div className="row">
          <button type="submit" disabled={busy || !title.trim()}>
            {busy ? "Saving…" : editing ? "Save changes" : "Add task"}
          </button>
          <button type="button" className="quiet" onClick={onCancel}>
            Cancel
          </button>
        </div>
      </form>
    </section>
  );
}
