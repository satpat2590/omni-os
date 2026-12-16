import { CheckCircle2, Clock, PanelRight, Plus, SlidersHorizontal, Trees, WifiOff, X } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  ApiError,
  api,
  type Completion,
  type Connection,
  type CreditFilter,
  can,
  newRequestId,
  Offline,
  type SkillTree,
  type Task,
} from "./api/client";
import { Complete } from "./screens/Complete";
import { History } from "./screens/History";
import { Pair } from "./screens/Pair";
import { Settings } from "./screens/Settings";
import { SoulTree, type SoulTreePulse } from "./screens/SoulTree";
import { TaskForm } from "./screens/TaskForm";
import { Today } from "./screens/Today";
import { forgetDevice, loadConnection, saveConnection, suggestedBridge } from "./store/connection";
import { cachedRead, kv } from "./store/db";
import { type CheckInResult, pending, type QueuedCheckIn, replay } from "./store/queue";
import { creditOf } from "./tasks";
import { computeAtmaAura } from "./theme/domains";

type PrimaryTab = "tree" | "today" | "history" | "settings";

type View =
  | { name: PrimaryTab }
  | { name: "add"; returnTo: "tree" | "today" }
  | { name: "edit"; task: Task; returnTo: "tree" | "today" }
  | { name: "complete"; task: Task; returnTo: "tree" | "today" };

const PAGE_SIZE = 50;
const THEME_STORAGE_KEY = "atma:theme";

const isOffline = (error: unknown) => error instanceof Offline;

function loadInitialTheme(): "dark" | "light" {
  try {
    return window.localStorage.getItem(THEME_STORAGE_KEY) === "light" ? "light" : "dark";
  } catch {
    return "dark";
  }
}

export function App() {
  const [conn, setConn] = useState<Connection | null | undefined>(undefined);
  const [view, setView] = useState<View>({ name: "tree" });
  const [theme, setTheme] = useState<"dark" | "light">(loadInitialTheme);
  const [credit, setCredit] = useState<CreditFilter>("all");
  const [dharmaDocked, setDharmaDocked] = useState(false);

  const [tasks, setTasks] = useState<Task[] | null>(null);
  const [completions, setCompletions] = useState<Completion[] | null>(null);
  const [hasMoreCompletions, setHasMoreCompletions] = useState(false);
  const [loadingMoreCompletions, setLoadingMoreCompletions] = useState(false);
  const [skillTree, setSkillTree] = useState<SkillTree | null>(null);
  const [pulseSignal, setPulseSignal] = useState<SoulTreePulse | null>(null);

  const [queued, setQueued] = useState<QueuedCheckIn[]>([]);
  const [savedAt, setSavedAt] = useState<string | null>(null);
  const [flash, setFlash] = useState<string | null>(null);
  const [revoked, setRevoked] = useState(false);
  const [online, setOnline] = useState(() => navigator.onLine);

  const creditRef = useRef<CreditFilter>(credit);
  creditRef.current = credit;

  // Apply theme to document root & meta theme-color
  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) {
      meta.setAttribute("content", theme === "light" ? "#f4f1e8" : "#080d0c");
    }
    try {
      window.localStorage.setItem(THEME_STORAGE_KEY, theme);
    } catch {
      // ignore storage restrictions
    }
  }, [theme]);

  useEffect(() => {
    loadConnection().then((saved) => setConn(saved ?? null));
  }, []);

  const fetchSkillTree = useCallback(async (c: Connection, activeCredit: CreditFilter) => {
    try {
      if (activeCredit === "all") {
        const read = await cachedRead("skillTree", () => api.getSkillTree(c, "all"), isOffline);
        setSkillTree(read.value);
      } else {
        const nextTree = await api.getSkillTree(c, activeCredit);
        setSkillTree(nextTree);
      }
    } catch {
      // Optional on older bridges or offline without cache
    }
  }, []);

  const refresh = useCallback(
    async (c: Connection, activeCredit: CreditFilter = creditRef.current) => {
      setQueued(await pending());
      try {
        const read = await cachedRead("tasks", () => api.listTasks(c), isOffline);
        setTasks(read.value);
        setSavedAt(read.savedAt);
      } catch (error) {
        if (error instanceof ApiError && error.status === 401) return setRevoked(true);
        setFlash(
          error instanceof Offline
            ? "Can't reach the bridge, and there is no saved copy yet."
            : String(error),
        );
        setTasks((current) => current ?? []);
      }
      try {
        const read = await cachedRead("completions", () => api.listCompletions(c, PAGE_SIZE, 0), isOffline);
        setCompletions(read.value);
        setHasMoreCompletions(read.value.length >= PAGE_SIZE);
      } catch (error) {
        if (!(error instanceof Offline)) setFlash((error as Error).message);
        setCompletions((current) => current ?? []);
      }
      await fetchSkillTree(c, activeCredit);
    },
    [fetchSkillTree],
  );

  const sync = useCallback(
    async (c: Connection) => {
      const result = await replay(c);
      const notes: string[] = [];
      if (result.sent) notes.push(`Sent ${result.sent} saved check-in${result.sent === 1 ? "" : "s"}.`);
      for (const r of result.refused) notes.push(`“${r.item.taskTitle}” wasn't recorded: ${r.error}`);
      if (notes.length) setFlash(notes.join(" "));
      await refresh(c);
    },
    [refresh],
  );

  useEffect(() => {
    if (!conn) return;
    sync(conn);
    const up = () => {
      setOnline(true);
      sync(conn);
    };
    const down = () => setOnline(false);
    window.addEventListener("online", up);
    window.addEventListener("offline", down);
    const timer = window.setInterval(() => {
      pending().then((items) => {
        if (items.length) sync(conn);
      });
    }, 30000);
    return () => {
      window.removeEventListener("online", up);
      window.removeEventListener("offline", down);
      window.clearInterval(timer);
    };
  }, [conn, sync]);

  // Refetch Soul Tree whenever the active credit filter changes
  const handleCreditChange = useCallback(
    (nextCredit: CreditFilter) => {
      setCredit(nextCredit);
      if (conn) {
        void fetchSkillTree(conn, nextCredit);
      }
    },
    [conn, fetchSkillTree],
  );

  const aura = useMemo(() => computeAtmaAura(skillTree), [skillTree]);

  const needsOwnerCount = useMemo(
    () => (completions ?? []).filter((c) => creditOf(c) === "needs_owner").length,
    [completions],
  );

  if (conn === undefined) return null;
  if (conn === null) {
    return (
      <Pair
        suggested={suggestedBridge(window.location)}
        onPaired={async (paired) => {
          await saveConnection(paired);
          setRevoked(false);
          setView({ name: "tree" });
          setConn(paired);
        }}
      />
    );
  }

  const canManage = can(conn, "manage");
  const canCheckInPerm = can(conn, "check_in");
  const canConfirmPerm = can(conn, "confirm");

  async function signOut() {
    if (conn) {
      await api.logout(conn).catch(() => {});
    }
    await forgetDevice();
    setTasks(null);
    setCompletions(null);
    setHasMoreCompletions(false);
    setSkillTree(null);
    setQueued([]);
    setSavedAt(null);
    setFlash(null);
    setDharmaDocked(false);
    setConn(null);
  }

  function checkedIn(result: CheckInResult, task: Task, returnTo: "tree" | "today") {
    setFlash(
      result.status === "sent"
        ? result.receipt.message
        : "You're offline. The check-in is saved on this device and will be sent when you're back.",
    );
    setPulseSignal({
      id: Date.now(),
      tagIds: (task.soul_tree_paths ?? []).map((p) => p.tag_id),
      category: task.category,
    });
    setView({ name: returnTo });
    if (conn) void refresh(conn);
  }

  function saved(task: Task, wasEdit: boolean, returnTo: "tree" | "today") {
    setFlash(wasEdit ? `Saved “${task.title}”.` : `Added “${task.title}”.`);
    setView({ name: returnTo });
    if (conn) void refresh(conn);
  }

  async function quickAdd(title: string) {
    if (!conn) return;
    const created = await api.createTask(conn, { title }, newRequestId());
    setFlash(`Added “${created.title}”.`);
    await refresh(conn);
  }

  async function archiveTask(task: Task) {
    if (!conn) return;
    try {
      await api.archiveTask(conn, task.id, newRequestId());
      setFlash(`Archived “${task.title}”.`);
      await refresh(conn);
    } catch (err) {
      setFlash(err instanceof Offline ? "Archiving tasks needs the bridge." : (err as Error).message);
    }
  }

  async function confirmed(updated: Completion) {
    if (!Array.isArray(completions)) return;
    const next = completions.map((c) => (c.id === updated.id ? updated : c));
    setCompletions(next);
    await kv.set("cache:completions", { at: new Date().toISOString(), value: next });
    setFlash(`Confirmed “${updated.task_title}”.`);
    if (conn) void fetchSkillTree(conn, creditRef.current);
  }

  function reclassified(task: Task) {
    setFlash(`Updated the Soul Tree node of “${task.title}”. Its points follow it.`);
    if (conn) void refresh(conn);
  }

  async function loadMoreCompletions() {
    if (!conn || !Array.isArray(completions) || loadingMoreCompletions) return;
    setLoadingMoreCompletions(true);
    try {
      const page = await api.listCompletions(conn, PAGE_SIZE, completions.length);
      setCompletions((cur) => {
        const existing = new Set((cur ?? []).map((c) => c.id));
        const merged = [...(cur ?? []), ...page.filter((c) => !existing.has(c.id))];
        return merged;
      });
      setHasMoreCompletions(page.length >= PAGE_SIZE);
    } catch (err) {
      setFlash(err instanceof Offline ? "Loading more history needs the bridge." : (err as Error).message);
    } finally {
      setLoadingMoreCompletions(false);
    }
  }

  const activeTab: PrimaryTab =
    view.name === "add" || view.name === "edit" || view.name === "complete" ? view.returnTo : view.name;

  const navItems: { id: PrimaryTab; label: string; mobileLabel: string; icon: typeof Trees }[] = [
    { id: "tree", label: "Soul Tree", mobileLabel: "Tree", icon: Trees },
    { id: "today", label: "Dharma", mobileLabel: "Dharma", icon: CheckCircle2 },
    { id: "history", label: "History", mobileLabel: "History", icon: Clock },
    { id: "settings", label: "Settings", mobileLabel: "Settings", icon: SlidersHorizontal },
  ];

  const isTreeView = view.name === "tree";

  return (
    <div className="flex min-h-dvh flex-col">
      {/* Sticky Frosted Glass Top Navigation Bar */}
      <header
        className="sanctuary-glass-strong sticky top-0 z-30 border-x-0 border-t-0"
        style={{ height: "3.5rem" }}
      >
        <div className="mx-auto flex h-full max-w-[1600px] items-center justify-between gap-3 px-4 sm:px-5">
          {/* Left: Atma wordmark + live Aura Orb */}
          <button
            type="button"
            onClick={() => setView({ name: "tree" })}
            className="flex min-w-0 items-center gap-2.5 rounded-xl px-1.5 py-1 text-left transition-opacity hover:opacity-90"
          >
            <span
              className="h-6 w-6 shrink-0 rounded-full"
              style={{
                background: aura.orbCss,
                boxShadow: aura.dormant ? undefined : `0 0 16px -2px ${aura.primaryColor}`,
                border: "1px solid rgba(255,255,255,0.22)",
              }}
              aria-hidden="true"
            />
            <span
              className="font-display text-lg font-semibold tracking-tight"
              style={{ color: "var(--ink-primary)" }}
            >
              Atma
            </span>
            <span className="hidden truncate text-xs lg:inline" style={{ color: "var(--ink-muted)" }}>
              · {aura.label}
            </span>
          </button>

          {/* Center: Desktop Primary Nav */}
          <nav aria-label="Main" className="hidden items-center gap-1 md:flex">
            {navItems.map(({ id, label, icon: Icon }) => {
              const current = activeTab === id;
              return (
                <button
                  key={id}
                  type="button"
                  aria-current={current ? "page" : undefined}
                  onClick={() => setView({ name: id })}
                  className="relative inline-flex items-center gap-2 rounded-xl px-3.5 py-1.5 text-sm font-medium transition-all"
                  style={{
                    background: current ? "var(--accent-emerald-soft)" : "transparent",
                    border: `1px solid ${current ? "color-mix(in srgb, var(--accent-emerald) 38%, transparent)" : "transparent"}`,
                    color: current ? "var(--ink-primary)" : "var(--ink-secondary)",
                  }}
                >
                  <Icon
                    className="h-4 w-4"
                    style={{ color: current ? "var(--accent-emerald)" : "var(--ink-muted)" }}
                    aria-hidden="true"
                  />
                  <span>{label}</span>
                  {id === "history" && needsOwnerCount > 0 && (
                    <span
                      className="h-2 w-2 rounded-full"
                      style={{ backgroundColor: "var(--accent-amber)" }}
                      title={`${needsOwnerCount} awaiting confirmation`}
                      aria-hidden="true"
                    />
                  )}
                </button>
              );
            })}
          </nav>

          {/* Right: Dockable Dharma Toggle (desktop on Tree) + Quick + Add */}
          <div className="flex items-center gap-2">
            {isTreeView && (
              <button
                type="button"
                aria-pressed={dharmaDocked}
                onClick={() => setDharmaDocked((open) => !open)}
                className="sanctuary-btn-ghost hidden px-3 py-1.5 text-xs md:inline-flex"
                style={
                  dharmaDocked
                    ? {
                        background: "var(--accent-emerald-soft)",
                        borderColor: "color-mix(in srgb, var(--accent-emerald) 45%, transparent)",
                        color: "var(--ink-primary)",
                      }
                    : undefined
                }
              >
                <PanelRight className="h-3.5 w-3.5" aria-hidden="true" />
                <span>Today</span>
              </button>
            )}
            {canManage && (
              <button
                type="button"
                className="sanctuary-btn-primary px-3 py-1.5 text-xs"
                onClick={() => setView({ name: "add", returnTo: isTreeView ? "tree" : "today" })}
              >
                <Plus className="h-3.5 w-3.5" aria-hidden="true" />
                <span>Add</span>
              </button>
            )}
          </div>
        </div>
      </header>

      {/* Status / Revoked / Flash Banners */}
      {(!online || savedAt || revoked || flash) && (
        <div
          className={
            isTreeView
              ? "pointer-events-none fixed top-16 left-1/2 z-40 flex w-full max-w-xl -translate-x-1/2 flex-col gap-2 px-4"
              : "mx-auto flex w-full max-w-4xl flex-col gap-2 px-4 pt-3 sm:px-6"
          }
        >
          {(!online || savedAt) && (
            <p
              className="sanctuary-glass pointer-events-auto flex items-center gap-2 rounded-xl px-4 py-2.5 text-xs sm:text-sm"
              role="status"
              style={{ color: "var(--ink-secondary)" }}
            >
              <WifiOff
                className="h-4 w-4 shrink-0"
                style={{ color: "var(--accent-amber)" }}
                aria-hidden="true"
              />
              <span>
                {online ? "Can't reach the bridge." : "You're offline."}
                {savedAt && ` Showing what was saved ${new Date(savedAt).toLocaleString()}.`}
                {queued.length > 0 &&
                  ` ${queued.length} check-in${queued.length === 1 ? "" : "s"} waiting to send.`}
              </span>
            </p>
          )}

          {revoked && (
            <p
              className="sanctuary-glass pointer-events-auto flex flex-wrap items-center justify-between gap-2 rounded-xl px-4 py-2.5 text-sm"
              role="alert"
              style={{
                borderColor: "color-mix(in srgb, var(--accent-rose) 45%, transparent)",
                color: "var(--accent-rose)",
              }}
            >
              <span>This device&apos;s connection was revoked.</span>
              <button type="button" className="sanctuary-btn-danger px-3 py-1 text-xs" onClick={signOut}>
                Sign in again
              </button>
            </p>
          )}

          {flash && (
            <p
              className="sanctuary-glass pointer-events-auto flex items-center justify-between gap-3 rounded-xl px-4 py-2.5 text-sm"
              role="status"
              style={{
                borderColor: "color-mix(in srgb, var(--accent-emerald) 35%, transparent)",
                color: "var(--ink-primary)",
              }}
            >
              <span>{flash}</span>
              <button
                type="button"
                className="shrink-0 rounded-lg p-1 transition-colors hover:opacity-80"
                style={{ color: "var(--ink-muted)" }}
                aria-label="Dismiss"
                onClick={() => setFlash(null)}
              >
                <X className="h-4 w-4" />
              </button>
            </p>
          )}
        </div>
      )}

      {/* Main Content */}
      <main className={isTreeView ? "relative flex min-h-0 flex-1 overflow-hidden" : "flex-1"}>
        {isTreeView && (
          <div className="flex h-[calc(100dvh-3.5rem)] w-full min-w-0 flex-1 overflow-hidden pb-16 md:pb-0">
            <div className="relative h-full min-w-0 flex-1">
              <SoulTree
                conn={conn}
                skillTree={skillTree}
                credit={credit}
                onCreditChange={handleCreditChange}
                theme={theme}
                canCheckIn={canCheckInPerm}
                canManage={canManage}
                onCompleteTask={(task) => setView({ name: "complete", task, returnTo: "tree" })}
                onAddTask={() => setView({ name: "add", returnTo: "tree" })}
                pulseSignal={pulseSignal}
                dharmaDocked={dharmaDocked}
              />
            </div>

            {dharmaDocked && (
              <aside
                aria-label="Docked Today drawer"
                className="sanctuary-glass-strong hidden h-full w-[380px] shrink-0 flex-col border-y-0 border-r-0 md:flex"
              >
                <Today
                  compact
                  tasks={tasks}
                  queued={queued}
                  canManage={canManage}
                  canCheckInAtAll={canCheckInPerm}
                  onAdd={() => setView({ name: "add", returnTo: "tree" })}
                  onEdit={(task) => setView({ name: "edit", task, returnTo: "tree" })}
                  onArchive={archiveTask}
                  onQuickAdd={quickAdd}
                  onComplete={(task) => setView({ name: "complete", task, returnTo: "tree" })}
                  onCloseDrawer={() => setDharmaDocked(false)}
                />
              </aside>
            )}
          </div>
        )}

        {view.name === "today" && (
          <Today
            tasks={tasks}
            queued={queued}
            canManage={canManage}
            canCheckInAtAll={canCheckInPerm}
            onAdd={() => setView({ name: "add", returnTo: "today" })}
            onEdit={(task) => setView({ name: "edit", task, returnTo: "today" })}
            onArchive={archiveTask}
            onQuickAdd={quickAdd}
            onComplete={(task) => setView({ name: "complete", task, returnTo: "today" })}
          />
        )}

        {view.name === "add" && (
          <TaskForm
            conn={conn}
            onSaved={(task) => saved(task, false, view.returnTo)}
            onCancel={() => setView({ name: view.returnTo })}
          />
        )}

        {view.name === "edit" && (
          <TaskForm
            conn={conn}
            task={view.task}
            onSaved={(task) => saved(task, true, view.returnTo)}
            onCancel={() => setView({ name: view.returnTo })}
          />
        )}

        {view.name === "complete" && (
          <Complete
            conn={conn}
            task={view.task}
            onDone={(result) => checkedIn(result, view.task, view.returnTo)}
            onCancel={() => setView({ name: view.returnTo })}
          />
        )}

        {view.name === "history" && (
          <History
            conn={conn}
            completions={completions}
            skillTree={skillTree}
            queued={queued}
            canConfirm={canConfirmPerm}
            onConfirmed={confirmed}
            canManage={canManage}
            onReclassified={reclassified}
            hasMore={hasMoreCompletions}
            loadingMore={loadingMoreCompletions}
            onLoadMore={loadMoreCompletions}
          />
        )}

        {view.name === "settings" && (
          <Settings
            conn={conn}
            theme={theme}
            onThemeChange={setTheme}
            onSignOut={signOut}
            onFlash={setFlash}
          />
        )}
      </main>

      {/* Mobile Bottom Tab Bar (< 768px) */}
      <nav
        aria-label="Mobile navigation"
        className="sanctuary-glass-strong fixed inset-x-0 bottom-0 z-30 grid grid-cols-4 border-x-0 border-b-0 px-2 pt-1.5 pb-[max(0.5rem,env(safe-area-inset-bottom))] md:hidden"
      >
        {navItems.map(({ id, mobileLabel, icon: Icon }) => {
          const current = activeTab === id;
          return (
            <button
              key={id}
              type="button"
              aria-current={current ? "page" : undefined}
              onClick={() => setView({ name: id })}
              className="relative flex flex-col items-center justify-center gap-0.5 rounded-xl py-1.5 text-[11px] font-medium transition-colors"
              style={{
                color: current ? "var(--accent-emerald)" : "var(--ink-secondary)",
              }}
            >
              <Icon className="h-4 w-4" aria-hidden="true" />
              <span>{mobileLabel}</span>
              {id === "history" && needsOwnerCount > 0 && (
                <span
                  className="absolute top-1.5 right-1/3 h-1.5 w-1.5 rounded-full"
                  style={{ backgroundColor: "var(--accent-amber)" }}
                  aria-hidden="true"
                />
              )}
            </button>
          );
        })}
      </nav>
    </div>
  );
}
