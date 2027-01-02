import { CheckCircle2, ExternalLink, Link2, Plus } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { type BhasaErrorProfile, callAuthed, isLocalConnection } from "../lib/api";
import { describeLanguage, LANGUAGE_CATALOG } from "../lib/roadmap";
import type { HostConnection } from "../lib/storage";
import { treeMetaForPack } from "../lib/tree";

export interface DharmaTask {
  id: number;
  title: string;
  description?: string | null;
  is_active: boolean;
  kind?: string;
  category?: string | null;
  progress?: { done?: number; target?: number } | null;
  classification?: {
    node_id?: string | null;
    path?: string[] | null;
  } | null;
  soul_tree_paths?: { path: string[] }[];
}

interface Exam {
  id: string;
  language: string;
  levels: { id: string; latest?: { passed: boolean } | null }[];
}

export function partitionDharmaTasks(
  list: DharmaTask[],
  packId: string,
): { languageTasks: DharmaTask[]; otherTasks: DharmaTask[] } {
  const lang = describeLanguage({ pack_id: packId });
  const specificTerms = new Set(lang.keywords.map((k) => k.toLowerCase()).filter((k) => k.length > 2));
  const genericTerms = ["language", "languages", "bhasa", "vocab", "grammar"];
  const otherLangEntries = Object.entries(LANGUAGE_CATALOG).filter(([id]) => id !== packId);

  const active = list.filter((t) => t.is_active && t.kind !== "errand");
  const specific: DharmaTask[] = [];
  const generalLang: DharmaTask[] = [];
  const other: DharmaTask[] = [];

  for (const task of active) {
    const nodeId = (task.classification?.node_id ?? "").toLowerCase();
    const classPath = (task.classification?.path ?? []).map((p) => p.toLowerCase());
    const legacyPaths = (task.soul_tree_paths ?? []).flatMap((p) => p.path.map((seg) => seg.toLowerCase()));
    const allSegments = [...classPath, ...legacyPaths];
    const haystack =
      `${task.title} ${task.description ?? ""} ${nodeId} ${allSegments.join(" ")}`.toLowerCase();

    const matchesOtherLanguageNode = otherLangEntries.some(
      ([otherId, entry]) =>
        nodeId.includes(`languages/${entry.name.toLowerCase()}`) || nodeId.includes(`languages/${otherId}`),
    );
    const matchesCurrentNode =
      nodeId.includes(`languages/${lang.name.toLowerCase()}`) ||
      nodeId.includes(`languages/${packId.toLowerCase()}`);

    const matchesSpecific =
      matchesCurrentNode ||
      (!matchesOtherLanguageNode && Array.from(specificTerms).some((term) => haystack.includes(term)));
    const matchesOtherLanguage =
      !matchesSpecific &&
      (matchesOtherLanguageNode ||
        otherLangEntries.some(([, entry]) =>
          entry.keywords.some((k) => k.length > 2 && haystack.includes(k.toLowerCase())),
        ));
    const matchesAnyLanguage =
      !matchesOtherLanguage &&
      (nodeId.startsWith("mental/languages") ||
        allSegments.includes("languages") ||
        genericTerms.some((term) => haystack.includes(term)));

    if (matchesSpecific) {
      specific.push(task);
    } else if (matchesAnyLanguage) {
      generalLang.push(task);
    } else {
      other.push(task);
    }
  }

  return {
    languageTasks: [...specific, ...generalLang],
    otherTasks: other,
  };
}

export function pickDefaultDharmaTask(
  list: DharmaTask[],
  packId: string,
  unitSoulTreeNodes?: string[],
): DharmaTask | undefined {
  const { languageTasks } = partitionDharmaTasks(list, packId);
  if (!languageTasks.length) return undefined;
  const normalizedNodes = (unitSoulTreeNodes ?? []).map((n) => n.trim().toLowerCase()).filter(Boolean);
  if (normalizedNodes.length) {
    const unitMatch = languageTasks.find((task) => {
      const nodeId = (task.classification?.node_id ?? "").toLowerCase();
      return (
        Boolean(nodeId) &&
        normalizedNodes.some(
          (un) => un === nodeId || un.startsWith(`${nodeId}/`) || nodeId.startsWith(`${un}/`),
        )
      );
    });
    if (unitMatch) return unitMatch;
  }
  return languageTasks[0];
}

function dharmaStorageKey(conn: HostConnection, packId: string): string {
  return `bhasa:dharma-link:${conn.bridge}:${conn.connectionId}:${packId}`;
}

export type DharmaLinkPreference = { mode: "auto" } | { mode: "none" } | { mode: "task"; taskId: number };

export function readStoredDharmaPreference(conn: HostConnection, packId: string): DharmaLinkPreference {
  try {
    const raw = localStorage.getItem(dharmaStorageKey(conn, packId));
    if (raw === "none") return { mode: "none" };
    const parsed = raw ? Number(raw) : Number.NaN;
    if (Number.isInteger(parsed) && parsed > 0) return { mode: "task", taskId: parsed };
    return { mode: "auto" };
  } catch {
    return { mode: "auto" };
  }
}

export function writeStoredDharmaPreference(
  conn: HostConnection,
  packId: string,
  pref: DharmaLinkPreference,
): void {
  try {
    const key = dharmaStorageKey(conn, packId);
    if (pref.mode === "none") localStorage.setItem(key, "none");
    else if (pref.mode === "task") localStorage.setItem(key, String(pref.taskId));
    else localStorage.removeItem(key);
  } catch {
    // ignore unavailable storage
  }
}

export function resolveDharmaTaskForPack(
  conn: HostConnection,
  packId: string,
  tasks: DharmaTask[],
  unitSoulTreeNodes?: string[],
): DharmaTask | undefined {
  const pref = readStoredDharmaPreference(conn, packId);
  if (pref.mode === "none") return undefined;
  if (pref.mode === "task") {
    const existing = tasks.find((t) => t.is_active && t.id === pref.taskId);
    if (existing) return existing;
  }
  return pickDefaultDharmaTask(tasks, packId, unitSoulTreeNodes);
}

export function readStoredDharmaTaskId(conn: HostConnection, packId: string): number | undefined {
  const pref = readStoredDharmaPreference(conn, packId);
  return pref.mode === "task" ? pref.taskId : undefined;
}

export function writeStoredDharmaTaskId(
  conn: HostConnection,
  packId: string,
  taskId: number | undefined,
): void {
  writeStoredDharmaPreference(conn, packId, taskId ? { mode: "task", taskId } : { mode: "auto" });
}

export interface TagRecord {
  id: number;
  category: string;
  path: string[];
}

export function slugifyTagSegment(segment: string): string {
  return segment
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "");
}

export async function resolveTagIdForSoulTreeNode(
  conn: HostConnection,
  soulTreeNode?: string | null,
): Promise<number | undefined> {
  const target = soulTreeNode?.trim().toLowerCase();
  if (!target || isLocalConnection(conn)) return undefined;
  try {
    const tags = await callAuthed<TagRecord[]>(conn, "GET", "/api/tags");
    if (!Array.isArray(tags) || !tags.length) return undefined;
    const bySlug = new Map<string, number>();
    for (const tag of tags) {
      if (!tag || typeof tag.id !== "number" || !tag.category || !Array.isArray(tag.path)) continue;
      const slugPath = [tag.category, ...tag.path].map(slugifyTagSegment).filter(Boolean).join("/");
      if (slugPath && !bySlug.has(slugPath)) {
        bySlug.set(slugPath, tag.id);
      }
    }
    const parts = target.split("/").filter(Boolean);
    for (let depth = parts.length; depth >= 1; depth--) {
      const candidate = parts.slice(0, depth).join("/");
      const found = bySlug.get(candidate);
      if (found !== undefined) return found;
    }
    return undefined;
  } catch {
    return undefined;
  }
}

export function localDateKey(now = new Date()): string {
  const year = now.getFullYear();
  const month = String(now.getMonth() + 1).padStart(2, "0");
  const day = String(now.getDate()).padStart(2, "0");
  return `${year}-${month}-${day}`;
}

function dharmaCheckInDayKey(conn: HostConnection, taskId: number): string {
  return `bhasa:dharma-checkin-day:${conn.bridge}:${conn.connectionId}:${taskId}`;
}

export function wasDharmaTaskCheckedInToday(conn: HostConnection, taskId: number, now = new Date()): boolean {
  try {
    return localStorage.getItem(dharmaCheckInDayKey(conn, taskId)) === localDateKey(now);
  } catch {
    return false;
  }
}

export function markDharmaTaskCheckedInToday(conn: HostConnection, taskId: number, now = new Date()): void {
  try {
    localStorage.setItem(dharmaCheckInDayKey(conn, taskId), localDateKey(now));
  } catch {
    // ignore unavailable storage
  }
}

export async function checkInDharmaTask(
  conn: HostConnection,
  taskId: number,
  sessionId: string,
  summary: string,
): Promise<void> {
  await callAuthed(conn, "POST", `/api/tasks/${taskId}/complete`, {
    request_id: `bhasa-checkin:${sessionId}:${taskId}`,
    notes: summary,
    evidence: {
      source: "bhasa",
      external_id: sessionId,
      summary,
    },
  });
  markDharmaTaskCheckedInToday(conn, taskId);
}

export function DharmaSyncPanel({
  conn,
  pack,
  sessionId,
  summary,
  linkedTaskId,
  linkedTaskTitle,
  soulTreeNode,
  defaultTaskTitle,
  alreadyCheckedIn = false,
  onCheckedIn,
  onTaskLinked,
  onTakeSkillTest,
}: {
  conn: HostConnection;
  pack: string;
  sessionId?: string;
  summary: string;
  linkedTaskId?: number;
  linkedTaskTitle?: string;
  soulTreeNode?: string | null;
  defaultTaskTitle?: string;
  alreadyCheckedIn?: boolean;
  onCheckedIn?: (taskId: number) => void;
  onTaskLinked?: (task: DharmaTask) => void;
  onTakeSkillTest?: () => void;
}) {
  const lang = describeLanguage({ pack_id: pack });
  const initialTitle = defaultTaskTitle?.trim() || `Practice ${lang.name}`;
  const [checkingIn, setCheckingIn] = useState(false);
  const [checkedInNow, setCheckedInNow] = useState(false);
  const [forceExtra, setForceExtra] = useState(false);
  const [creating, setCreating] = useState(false);
  const [savingTask, setSavingTask] = useState(false);
  const [newTitle, setNewTitle] = useState(initialTitle);
  const [error, setError] = useState("");
  const [extraSeq, setExtraSeq] = useState(0);

  useEffect(() => {
    setNewTitle(initialTitle);
  }, [initialTitle]);

  if (isLocalConnection(conn)) return null;

  const canCheckIn = conn.permissions.includes("check_in");
  const canManage = conn.permissions.includes("manage");
  if (!linkedTaskId && !canManage && !onTakeSkillTest) return null;
  if (linkedTaskId && !canCheckIn && !onTakeSkillTest) return null;

  const syncedToday = Boolean(
    linkedTaskId && (alreadyCheckedIn || checkedInNow || wasDharmaTaskCheckedInToday(conn, linkedTaskId)),
  );

  async function handleCheckIn() {
    if (!linkedTaskId || !canCheckIn || checkingIn) return;
    setCheckingIn(true);
    setError("");
    try {
      const baseId = sessionId?.trim() || `bhasa-sync:${pack}:${localDateKey()}`;
      const requestSessionId = forceExtra ? `${baseId}:extra-${extraSeq + 1}` : baseId;
      await checkInDharmaTask(conn, linkedTaskId, requestSessionId, summary);
      setCheckedInNow(true);
      setForceExtra(false);
      setExtraSeq((n) => n + 1);
      onCheckedIn?.(linkedTaskId);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not sync check-in to Dharma.");
    } finally {
      setCheckingIn(false);
    }
  }

  async function handleCreateAndLink() {
    if (!newTitle.trim() || savingTask) return;
    setSavingTask(true);
    setError("");
    try {
      const targetNode = soulTreeNode ?? treeMetaForPack(pack)?.subtree ?? null;
      const tagId = await resolveTagIdForSoulTreeNode(conn, targetNode);
      const created = await callAuthed<DharmaTask>(conn, "POST", "/api/tasks", {
        request_id: `bhasa-goal:${pack}:${Date.now()}`,
        title: newTitle.trim(),
        ...(tagId !== undefined ? { tag_id: tagId } : {}),
      });
      writeStoredDharmaPreference(conn, pack, { mode: "task", taskId: created.id });
      setCreating(false);
      onTaskLinked?.(created);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not create Dharma task.");
    } finally {
      setSavingTask(false);
    }
  }

  return (
    <div
      className="space-y-2.5 rounded-xl border p-3.5"
      style={{ background: "var(--surface-2)", borderColor: "var(--border-subtle)" }}
    >
      {error && (
        <p role="alert" className="text-xs" style={{ color: "var(--accent-rose)" }}>
          {error}
        </p>
      )}

      {linkedTaskId && canCheckIn ? (
        syncedToday && !forceExtra ? (
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p
              className="inline-flex items-center gap-1.5 text-xs font-medium"
              style={{ color: "var(--lime)" }}
            >
              <CheckCircle2 className="h-4 w-4" aria-hidden="true" />
              Synced to Dharma today{linkedTaskTitle ? ` (${linkedTaskTitle})` : ""}
            </p>
            <div className="flex flex-wrap items-center gap-2">
              <button type="button" className="bhasa-btn-ghost text-xs" onClick={() => setForceExtra(true)}>
                Log another check-in
              </button>
              {onTakeSkillTest && (
                <button type="button" className="bhasa-btn-ghost text-xs" onClick={onTakeSkillTest}>
                  Take Atma Skill Test
                </button>
              )}
            </div>
          </div>
        ) : (
          <div className="space-y-2">
            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                className="bhasa-btn-ghost text-xs"
                disabled={checkingIn}
                onClick={() => void handleCheckIn()}
              >
                {checkingIn
                  ? "Syncing to Dharma…"
                  : `Sync to Dharma${linkedTaskTitle ? `: ${linkedTaskTitle}` : ""}`}
              </button>
              {onTakeSkillTest && (
                <button type="button" className="bhasa-btn-ghost text-xs" onClick={onTakeSkillTest}>
                  Take Atma Skill Test
                </button>
              )}
            </div>
            <p className="text-xs" style={{ color: "var(--ink-muted)" }}>
              Logs an unverified attendance check-in. Pass an Atma Skill Test to earn Dokim verification.
            </p>
          </div>
        )
      ) : !linkedTaskId && canManage ? (
        creating ? (
          <div className="space-y-2">
            <div className="flex flex-col gap-2 sm:flex-row">
              <input
                type="text"
                aria-label="New Dharma task title"
                className="bhasa-input text-xs"
                value={newTitle}
                maxLength={180}
                onChange={(e) => setNewTitle(e.target.value)}
                placeholder={initialTitle}
              />
              <div className="flex shrink-0 gap-2">
                <button
                  type="button"
                  className="bhasa-btn-primary text-xs"
                  disabled={savingTask || !newTitle.trim()}
                  onClick={() => void handleCreateAndLink()}
                >
                  {savingTask ? "Creating…" : "Create & Link"}
                </button>
                <button
                  type="button"
                  className="bhasa-btn-ghost text-xs"
                  disabled={savingTask}
                  onClick={() => setCreating(false)}
                >
                  Cancel
                </button>
              </div>
            </div>
            {soulTreeNode && (
              <p className="font-mono text-[11px]" style={{ color: "var(--ink-muted)" }}>
                Target node · {soulTreeNode}
              </p>
            )}
          </div>
        ) : (
          <div className="flex flex-wrap items-center gap-2">
            <button type="button" className="bhasa-btn-ghost text-xs" onClick={() => setCreating(true)}>
              <Plus className="h-3.5 w-3.5" aria-hidden="true" />
              Create & link Dharma task
            </button>
            {onTakeSkillTest && (
              <button type="button" className="bhasa-btn-ghost text-xs" onClick={onTakeSkillTest}>
                Take Atma Skill Test
              </button>
            )}
          </div>
        )
      ) : (
        onTakeSkillTest && (
          <button type="button" className="bhasa-btn-ghost text-xs" onClick={onTakeSkillTest}>
            Take Atma Skill Test
          </button>
        )
      )}
    </div>
  );
}

export function TaskPicker({
  conn,
  pack = "ja",
  value,
  choose,
}: {
  conn: HostConnection;
  pack?: string;
  value?: number;
  choose: (id?: number) => void;
}) {
  const [tasks, setTasks] = useState<DharmaTask[]>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(false);
  async function load() {
    setBusy(true);
    try {
      const list = await callAuthed<DharmaTask[]>(conn, "GET", "/api/tasks");
      setTasks(list);
      setError(false);
    } catch {
      setError(true);
    } finally {
      setBusy(false);
    }
  }
  if (!tasks) {
    return (
      <div>
        {error && <p role="status">Dharma unavailable. You can still practice.</p>}
        <button type="button" className="bhasa-btn-ghost text-xs" disabled={busy} onClick={() => void load()}>
          {busy ? "Checking…" : "Link a Dharma task"}
        </button>
      </div>
    );
  }
  const { languageTasks, otherTasks } = partitionDharmaTasks(tasks, pack);
  if (!languageTasks.length && !otherTasks.length) {
    return <p className="text-sm">No active Dharma tasks yet. You can practice independently.</p>;
  }
  return (
    <label className="block text-sm">
      Dharma task
      <select
        className="bhasa-input mt-1"
        value={value ?? ""}
        onChange={(e) => choose(Number(e.target.value) || undefined)}
      >
        <option value="">Practice without a task</option>
        {languageTasks.length > 0 && (
          <optgroup label="Language goals">
            {languageTasks.map((t) => (
              <option key={t.id} value={t.id}>
                {t.title}
              </option>
            ))}
          </optgroup>
        )}
        {otherTasks.length > 0 && (
          <optgroup label={languageTasks.length > 0 ? "Other active Dharma tasks" : "Active Dharma tasks"}>
            {otherTasks.map((t) => (
              <option key={t.id} value={t.id}>
                {t.title}
              </option>
            ))}
          </optgroup>
        )}
      </select>
    </label>
  );
}

export function DharmaGoalBar({
  conn,
  pack,
  selectedTaskId,
  onSelectTask,
  initialTasks,
  unitNodes,
}: {
  conn: HostConnection;
  pack: string;
  selectedTaskId: number | undefined;
  onSelectTask: (id: number | undefined, title?: string, explicit?: boolean) => void;
  initialTasks?: DharmaTask[];
  unitNodes?: string[];
}) {
  const lang = describeLanguage({ pack_id: pack });
  const [tasks, setTasks] = useState<DharmaTask[] | null>(() => (initialTasks?.length ? initialTasks : null));
  const [loading, setLoading] = useState(!initialTasks?.length);
  const [error, setError] = useState("");
  const [creating, setCreating] = useState(false);
  const [newTitle, setNewTitle] = useState(`Practice ${lang.name} 3x a week`);
  const [savingTask, setSavingTask] = useState(false);

  const loadTasks = useCallback(async () => {
    setLoading(true);
    try {
      const list = await callAuthed<DharmaTask[]>(conn, "GET", "/api/tasks");
      setTasks(list);
      setError("");
    } catch {
      setError("Could not reach Dharma tasks right now. Practice still saves normally.");
    } finally {
      setLoading(false);
    }
  }, [conn]);

  useEffect(() => {
    void loadTasks();
  }, [loadTasks]);

  const { languageTasks, otherTasks } = partitionDharmaTasks(tasks ?? [], pack);
  const allSelectable = [...languageTasks, ...otherTasks];
  const currentTask = allSelectable.find((t) => t.id === selectedTaskId);

  useEffect(() => {
    if (!tasks) return;
    const pref = readStoredDharmaPreference(conn, pack);
    if (pref.mode === "none") return;
    if (currentTask) {
      onSelectTask(currentTask.id, currentTask.title, false);
      return;
    }
    const autoPick = pickDefaultDharmaTask(tasks, pack, unitNodes);
    if (autoPick) {
      onSelectTask(autoPick.id, autoPick.title, false);
    }
  }, [conn, currentTask, onSelectTask, pack, tasks, unitNodes]);

  async function handleCreateTask() {
    if (!newTitle.trim() || savingTask) return;
    setSavingTask(true);
    setError("");
    try {
      const targetNode = unitNodes?.[0] ?? treeMetaForPack(pack)?.subtree ?? null;
      const tagId = await resolveTagIdForSoulTreeNode(conn, targetNode);
      const created = await callAuthed<DharmaTask>(conn, "POST", "/api/tasks", {
        request_id: `bhasa-goal:${pack}:${Date.now()}`,
        title: newTitle.trim(),
        ...(tagId !== undefined ? { tag_id: tagId } : {}),
      });
      const nextList = [created, ...(tasks ?? [])];
      setTasks(nextList);
      setCreating(false);
      onSelectTask(created.id, created.title, true);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not create Dharma goal.");
    } finally {
      setSavingTask(false);
    }
  }

  const canManage = conn.permissions.includes("manage");

  return (
    <section className="bhasa-card space-y-3 p-5" aria-label="Dharma goal link">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Link2 className="h-4 w-4" style={{ color: "var(--lime)" }} aria-hidden="true" />
          <h2 className="bhasa-cap">Dharma Goal Link</h2>
          {currentTask && (
            <span
              className="inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 font-mono text-xs"
              style={{
                background: "var(--surface-active)",
                color: "var(--lime)",
              }}
            >
              <CheckCircle2 className="h-3 w-3" aria-hidden="true" />
              Linked
              {currentTask.progress?.target
                ? ` · ${currentTask.progress.done ?? 0}/${currentTask.progress.target}`
                : ""}
            </span>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {canManage && !creating && (
            <button type="button" className="bhasa-btn-ghost text-xs" onClick={() => setCreating(true)}>
              <Plus className="h-3.5 w-3.5" aria-hidden="true" />
              New {lang.name} goal
            </button>
          )}
          <a
            href={`${conn.bridge}/app/`}
            target="_blank"
            rel="noreferrer"
            className="bhasa-btn-ghost text-xs"
          >
            Open Dharma
            <ExternalLink className="h-3 w-3" aria-hidden="true" />
          </a>
        </div>
      </div>

      {error && (
        <p role="status" className="text-xs" style={{ color: "var(--accent-amber)" }}>
          {error}
        </p>
      )}

      {loading ? (
        <p className="text-xs" style={{ color: "var(--ink-muted)" }}>
          Loading your active Dharma goals…
        </p>
      ) : allSelectable.length > 0 ? (
        <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
          <select
            aria-label="Linked Dharma task"
            className="bhasa-input text-sm"
            value={selectedTaskId ?? ""}
            onChange={(e) => {
              const id = Number(e.target.value) || undefined;
              const picked = allSelectable.find((t) => t.id === id);
              onSelectTask(id, picked?.title, true);
            }}
          >
            <option value="">Practice without linking a Dharma task</option>
            {languageTasks.length > 0 && (
              <optgroup label={`${lang.name} & language goals`}>
                {languageTasks.map((t) => (
                  <option key={t.id} value={t.id}>
                    {t.title}
                    {t.progress?.target ? ` (${t.progress.done ?? 0}/${t.progress.target})` : ""}
                  </option>
                ))}
              </optgroup>
            )}
            {otherTasks.length > 0 && (
              <optgroup
                label={languageTasks.length > 0 ? "Other active Dharma tasks" : "Active Dharma tasks"}
              >
                {otherTasks.map((t) => (
                  <option key={t.id} value={t.id}>
                    {t.title}
                  </option>
                ))}
              </optgroup>
            )}
          </select>
        </div>
      ) : (
        <p className="text-xs" style={{ color: "var(--ink-muted)" }}>
          No active Dharma tasks found yet.{" "}
          {canManage
            ? `Create a ${lang.name} routine here to link your Bhasa practice directly to your Soul Tree.`
            : "Create a language task in Omni Dharma to link your practice."}
        </p>
      )}

      {creating && (
        <div className="flex flex-col gap-2 pt-1 sm:flex-row">
          <input
            type="text"
            aria-label="New Dharma goal title"
            className="bhasa-input text-sm"
            value={newTitle}
            maxLength={180}
            onChange={(e) => setNewTitle(e.target.value)}
            placeholder={`Practice ${lang.name} 3x a week`}
          />
          <div className="flex shrink-0 gap-2">
            <button
              type="button"
              className="bhasa-btn-primary text-xs"
              disabled={savingTask || !newTitle.trim()}
              onClick={() => void handleCreateTask()}
            >
              {savingTask ? "Creating…" : "Create & Link"}
            </button>
            <button
              type="button"
              className="bhasa-btn-ghost text-xs"
              disabled={savingTask}
              onClick={() => setCreating(false)}
            >
              Cancel
            </button>
          </div>
        </div>
      )}
    </section>
  );
}

export function StudyContext({
  conn,
  pack,
  profile,
  refresh,
}: {
  conn: HostConnection;
  pack: string;
  profile: BhasaErrorProfile | null;
  refresh: () => void;
}) {
  const [exams, setExams] = useState<Exam[]>();
  const [failed, setFailed] = useState(false);
  const ready = profile?.exam_readiness_hint.filter((h) => h.pack_id === pack && h.ready_for_atma_exam) ?? [];
  const eligible = ready.length > 0;
  useEffect(() => {
    if (!eligible) return;
    let active = true;
    function load() {
      callAuthed<Exam[]>(conn, "GET", "/api/exams")
        .then((list) => {
          if (active) {
            setExams(list);
            setFailed(false);
          }
        })
        .catch(() => {
          if (active) setFailed(true);
        });
    }
    function resume() {
      load();
      refresh();
    }
    load();
    window.addEventListener("focus", resume);
    return () => {
      active = false;
      window.removeEventListener("focus", resume);
    };
  }, [conn, eligible, refresh]);
  const pins = profile?.active_pins?.filter((p) => p.pack_id === pack) ?? [];
  const errors = profile?.top_error_tags?.filter((p) => p.pack_id === pack) ?? [];
  if (!eligible && !pins.length && !errors.length) return null;
  return (
    <section className="bhasa-card space-y-3 p-5">
      <h2 className="bhasa-cap">Focus & Weak Spots</h2>
      {pins.map((p) => (
        <p key={p.pin_id} className="text-sm">
          Pinned · {p.target_id} {p.reason && `— ${p.reason}`}
        </p>
      ))}
      {errors.map((e) => (
        <p key={e.tag} className="text-sm">
          Review · {e.tag.replaceAll("_", " ")} ({e.count})
        </p>
      ))}
      {eligible && (
        <p className="text-xs" style={{ color: "var(--ink-muted)" }}>
          Only Atma exams verify progression. Practice records participation.
        </p>
      )}
      {eligible &&
        (failed ? (
          <p className="text-sm">Atma exams unavailable. Reconnect and refresh to try again.</p>
        ) : !exams ? (
          <p className="text-sm">Checking exams…</p>
        ) : (
          ready.map((h) => {
            const exam = exams.find((e) => e.language === pack && e.levels.some((l) => l.id === h.level));
            if (!exam) return <p key={h.level}>No matching Atma exam for {h.level} yet.</p>;
            const params = new URLSearchParams({ exam: exam.id, level: h.level });
            const latest = exam.levels.find((l) => l.id === h.level)?.latest;
            return (
              <div key={h.level} className="space-y-2">
                {latest && (
                  <p className="text-sm">Latest exam · {latest.passed ? "Passed" : "Not passed yet"}</p>
                )}
                <a
                  className="bhasa-btn-primary text-sm"
                  target="_blank"
                  rel="noreferrer"
                  href={`${conn.bridge}/app/#/exams?${params}`}
                >
                  Open {h.level.toUpperCase()} in Atma Exams
                </a>
              </div>
            );
          })
        ))}
    </section>
  );
}
