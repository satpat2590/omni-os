import { useRef, useState } from "react";
import {
  api,
  type Connection,
  newRequestId,
  Offline,
  type Reclassify,
  type Task,
  type TreePath,
} from "../api/client";
import { domainPalette } from "../theme/domains";

type Homed = { category?: string | null; soul_tree_paths?: TreePath[] };

/** Every category a task counts in, its own first. */
export function taskCategories(task: Homed): string[] {
  const linked = (task.soul_tree_paths ?? []).map((p) => p.category);
  return Array.from(new Set((linked.length ? linked : [task.category]).filter((c): c is string => !!c)));
}

/** "Physical" or "Physical + Mental". */
export function categoriesLabel(categories: string[]): string {
  return categories.map((c) => domainPalette(c).label).join(" + ");
}

/** A pill with one dot per category: a task or check-in that counts in two places shows both. */
export function HomePill({
  categories,
  detail,
  title,
  className = "",
}: {
  categories: string[];
  detail?: string;
  title?: string;
  className?: string;
}) {
  const first = categories[0];
  if (!first) return null;
  const [r, g, b] = domainPalette(first).rgb;
  return (
    <span
      className={`sanctuary-pill ${className}`}
      style={{
        background: `rgba(${r}, ${g}, ${b}, 0.12)`,
        borderColor: `rgba(${r}, ${g}, ${b}, 0.28)`,
        color: "var(--ink-primary)",
      }}
      title={title}
    >
      <span className="inline-flex shrink-0 items-center -space-x-0.5" aria-hidden="true">
        {categories.map((category) => (
          <span
            key={category}
            className="h-1.5 w-1.5 rounded-full"
            style={{ backgroundColor: domainPalette(category).base }}
          />
        ))}
      </span>
      <span className="truncate">
        {categoriesLabel(categories)}
        {detail}
      </span>
    </span>
  );
}

/**
 * Whether one task also counts in its node's second home (Yoga: Physical, and Mental). Shows nothing
 * for a node with one home. The task's past points move with the choice, because points follow its nodes.
 */
export function SecondHomeSwitch({
  conn,
  task,
  onChanged,
}: {
  conn: Connection;
  task: { id: number; title: string; soul_tree_paths?: TreePath[] };
  onChanged: (task: Task) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // One request id per distinct change: a retry of the same change reuses it.
  const attempt = useRef<{ key: string; body: string } | null>(null);
  const node = task.soul_tree_paths?.[0];
  const home = node?.second_home;
  if (!node || !home) return null;

  async function change(linked: boolean) {
    if (!node) return;
    const body: Reclassify = { action: "set", tag_id: node.tag_id, second_home: linked };
    const text = JSON.stringify(body);
    if (attempt.current?.body !== text) attempt.current = { key: newRequestId(), body: text };
    setBusy(true);
    setError(null);
    try {
      const changed = await api.reclassifyTask(conn, task.id, body, attempt.current.key);
      attempt.current = null;
      onChanged(changed);
    } catch (failure) {
      setError(failure instanceof Offline ? "Changing this needs the bridge." : (failure as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="text-xs" style={{ color: "var(--ink-secondary)" }}>
      <label className="inline-flex cursor-pointer items-center gap-2">
        <input
          type="checkbox"
          checked={home.linked}
          disabled={busy}
          onChange={(event) => void change(event.target.checked)}
          aria-label={`Count ${task.title} as ${domainPalette(home.category).label} too`}
        />
        Also counts as {domainPalette(home.category).label}
      </label>
      {error && (
        <p role="alert" className="mt-1 mb-0" style={{ color: "var(--accent-rose)" }}>
          {error}
        </p>
      )}
    </div>
  );
}
