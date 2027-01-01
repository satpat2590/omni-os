import {
  Activity,
  CheckCircle2,
  ChevronDown,
  Clock,
  Command,
  Compass as CompassIcon,
  Cpu,
  GraduationCap,
  Menu,
  Moon,
  PanelLeftClose,
  PanelLeftOpen,
  PanelRight,
  Plug,
  Plus,
  Server,
  SlidersHorizontal,
  Sun,
  Trees,
  WifiOff,
  X,
} from "lucide-react";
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
  signOutPasskey,
  type Task,
} from "./api/client";
import { type HostCapabilities, hostApi } from "./api/host";
import { CommandPalette, type StudioRoute } from "./components/CommandPalette";
import { UpdateBanner, useDesktopUpdate } from "./components/UpdateBanner";
import { alreadyNotified, dueRoutines, markNotified, notificationsEnabled } from "./dueRoutines";
import { type HostProfile, platform } from "./platform";
import { BhasaDomain } from "./screens/BhasaDomain";
import { Calendar, type CalendarView } from "./screens/Calendar";
import { Compass } from "./screens/Compass";
import { Complete } from "./screens/Complete";
import { ExamOfferDialog } from "./screens/ExamOffer";
import { Exams } from "./screens/Exams";
import { History } from "./screens/History";
import { HostClassifier } from "./screens/HostClassifier";
import { HostJobs } from "./screens/HostJobs";
import { HostOverview } from "./screens/HostOverview";
import { Pair } from "./screens/Pair";
import { Plugins } from "./screens/Plugins";
import { RagaDomain } from "./screens/RagaDomain";
import { Settings } from "./screens/Settings";
import { SoulTree, type SoulTreePulse } from "./screens/SoulTree";
import { TaskForm } from "./screens/TaskForm";
import { Today } from "./screens/Today";
import { forgetDevice, loadConnection, saveConnection, suggestedBridge } from "./store/connection";
import { cachedRead, hostScope, saveCached } from "./store/db";
import { type CheckInResult, pending, type QueuedCheckIn, replay } from "./store/queue";
import { creditOf } from "./tasks";
import { computeAtmaAura } from "./theme/domains";

type View =
  | { name: StudioRoute }
  | { name: "add"; day?: string; returnTo: "tree" | "today" }
  | { name: "edit"; task: Task; returnTo: "tree" | "today" }
  | { name: "complete"; task: Task; returnTo: "tree" | "today" };

const PAGE_SIZE = 50;
const FILTER_ERROR = "Could not change the Soul Tree filter. Try again when connected.";
const THEME_STORAGE_KEY = "atma:theme";
const RAIL_STORAGE_KEY = "omni:rail-collapsed";

const isOffline = (error: unknown) => error instanceof Offline;

function loadInitialTheme(): "dark" | "light" {
  try {
    return window.localStorage.getItem(THEME_STORAGE_KEY) === "light" ? "light" : "dark";
  } catch {
    return "dark";
  }
}

function loadInitialRailCollapsed(): boolean {
  try {
    return window.localStorage.getItem(RAIL_STORAGE_KEY) === "1";
  } catch {
    return false;
  }
}

function activeHostLabel(conn: Connection, caps: HostCapabilities | null | undefined): string {
  let bridgeHost = conn.bridge;
  try {
    bridgeHost = new URL(conn.bridge).host;
  } catch {
    // keep raw string fallback
  }
  const customLabel = conn.label?.trim();
  if (customLabel && customLabel !== bridgeHost) return customLabel;
  const hostName = caps?.host_name?.trim();
  if (hostName) return hostName;
  return customLabel || bridgeHost || "Omni Host";
}

function breadcrumbFor(view: View): { section: string; page: string } {
  switch (view.name) {
    case "tree":
      return { section: "Atma", page: "Soul Tree" };
    case "compass":
      return { section: "Atma", page: "Compass" };
    case "today":
      return { section: "Atma", page: "Dharma" };
    case "history":
      return { section: "Atma", page: "History" };
    case "exams":
      return { section: "Atma", page: "Exams" };
    case "add":
      return { section: "Atma", page: "New Task" };
    case "edit":
      return { section: "Atma", page: "Edit Task" };
    case "complete":
      return { section: "Atma", page: "Check In" };
    case "raga":
      return { section: "Domains", page: "Raga" };
    case "bhasa":
      return { section: "Domains", page: "Bhasa" };
    case "host-overview":
      return { section: "Omni Host", page: "Overview" };
    case "host-jobs":
      return { section: "Omni Host", page: "Jobs & Ledger" };
    case "plugins":
      return { section: "Omni Host", page: "Plugins" };
    case "host-classifier":
      return { section: "Omni Host", page: "Odin" };
    case "settings":
      return { section: "Omni Host", page: "Settings & Access" };
  }
}

export function App() {
  const [conn, setConn] = useState<Connection | null | undefined>(undefined);
  const desktopUpdate = useDesktopUpdate();
  // The host on screen. A read that comes back after the owner switched host (a slow or timed-out
  // request to the old one) must not put the old host's tasks in front of the new one.
  const activeScopeRef = useRef<string | null>(null);
  activeScopeRef.current = conn ? hostScope(conn) : null;
  const isActive = useCallback((c: Connection) => activeScopeRef.current === hostScope(c), []);
  const [addingHostProfile, setAddingHostProfile] = useState(false);
  const [profiles, setProfiles] = useState<HostProfile[]>([]);
  const [profileMenuOpen, setProfileMenuOpen] = useState(false);

  const [calendar, setCalendar] = useState<CalendarView>({ mode: "List", day: new Date() });
  const [examLink] = useState(() => {
    const hash = window.location.hash;
    if (!/^#\/exams(?:\?|$)/.test(hash)) return null;
    const params = new URLSearchParams(hash.slice("#/exams".length));
    return { exam: params.get("exam"), level: params.get("level") };
  });
  const [view, setView] = useState<View>({ name: examLink ? "exams" : "tree" });
  const [theme, setTheme] = useState<"dark" | "light">(loadInitialTheme);
  const [railCollapsed, setRailCollapsed] = useState<boolean>(loadInitialRailCollapsed);
  const [mobileRailOpen, setMobileRailOpen] = useState(false);
  const [commandOpen, setCommandOpen] = useState(false);
  const [sittingExam, setSittingExam] = useState(false);
  const [examsRound, setExamsRound] = useState(0);
  const [dharmaDocked, setDharmaDocked] = useState(false);
  const [jumpToNodeId, setJumpToNodeId] = useState<string | null>(null);

  const [tasks, setTasks] = useState<Task[] | null>(null);
  const [completions, setCompletions] = useState<Completion[] | null>(null);
  const [hasMoreCompletions, setHasMoreCompletions] = useState(false);
  const [loadingMoreCompletions, setLoadingMoreCompletions] = useState(false);
  const [skillTree, setSkillTree] = useState<SkillTree | null>(null);
  const [pulseSignal, setPulseSignal] = useState<SoulTreePulse | null>(null);
  const [hostCaps, setHostCaps] = useState<HostCapabilities | null | undefined>(undefined);

  const [queued, setQueued] = useState<QueuedCheckIn[]>([]);
  const [savedAt, setSavedAt] = useState<string | null>(null);
  const [flash, setFlash] = useState<string | null>(null);
  const [revoked, setRevoked] = useState(false);
  const [online, setOnline] = useState(() => navigator.onLine);

  // Keep the displayed filter with the returned totals until the requested projection arrives.
  const credit = skillTree?.credit ?? "all";
  const treeRead = useRef<{ credit: CreditFilter; fallback?: CreditFilter }>({ credit: "all" });

  // Apply theme to document root & meta theme-color
  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) {
      meta.setAttribute("content", theme === "light" ? "#f5f5f0" : "#101110");
    }
    try {
      window.localStorage.setItem(THEME_STORAGE_KEY, theme);
    } catch {
      // ignore storage restrictions
    }
  }, [theme]);

  useEffect(() => {
    try {
      window.localStorage.setItem(RAIL_STORAGE_KEY, railCollapsed ? "1" : "0");
    } catch {
      // ignore storage restrictions
    }
  }, [railCollapsed]);

  const reloadProfiles = useCallback(async () => {
    if (!platform.capabilities.multiHost) return;
    try {
      setProfiles(await platform.listProfiles());
    } catch {
      // ignore if unavailable
    }
  }, []);

  useEffect(() => {
    void loadConnection().then(async (saved) => {
      if (saved?.auth === "passkey") {
        try {
          const identity = await api.whoami(saved);
          if (identity.id !== saved.connectionId) setRevoked(true);
        } catch (error) {
          // A missing network is not a revoked session: keep the saved connection so the
          // cached copy and offline check-in queue stay available until the bridge answers.
          if (error instanceof ApiError && (error.status === 401 || error.status === 403)) {
            setRevoked(true);
          }
        }
      }
      setConn(saved ?? null);
    });
    void reloadProfiles();
  }, [reloadProfiles]);

  // Global ⌘K / Ctrl+K shortcut for Command Palette
  useEffect(() => {
    if (!conn) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setCommandOpen((open) => !open);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [conn]);

  const fetchSkillTree = useCallback(
    async (c: Connection) => {
      if (!isActive(c)) return;
      // A refresh may overlap a filter change. Only the newest read for this host can win.
      const request = { ...treeRead.current };
      treeRead.current = request;
      const current = () => isActive(c) && treeRead.current === request;
      try {
        const tree =
          request.credit === "all"
            ? (await cachedRead(hostScope(c), "skillTree", () => api.getSkillTree(c, "all"), isOffline)).value
            : await api.getSkillTree(c, request.credit);
        if (!current()) return;
        treeRead.current = { credit: tree.credit ?? "all" };
        if (request.fallback) setFlash((message) => (message === FILTER_ERROR ? null : message));
        setSkillTree(tree);
      } catch {
        // Older bridges may not provide a tree. Report a failed explicit change only.
        if (current() && request.fallback) {
          treeRead.current = { credit: request.fallback };
          setFlash(FILTER_ERROR);
        }
      }
    },
    [isActive],
  );

  const fetchHostCaps = useCallback(
    async (c: Connection) => {
      try {
        const caps = await hostApi.getCapabilities(c);
        if (isActive(c)) setHostCaps(caps);
      } catch {
        // Degrade cleanly offline or on older bridges
      }
    },
    [isActive],
  );

  const refresh = useCallback(
    async (c: Connection) => {
      const queuedNow = await pending(c);
      if (!isActive(c)) return;
      setQueued(queuedNow);
      try {
        const read = await cachedRead(hostScope(c), "tasks", () => api.listTasks(c), isOffline);
        if (!isActive(c)) return;
        setTasks(read.value);
        setSavedAt(read.savedAt);
      } catch (error) {
        if (!isActive(c)) return;
        if (error instanceof ApiError && error.status === 401) return setRevoked(true);
        setFlash(
          error instanceof Offline
            ? "Can't reach the bridge, and there is no saved copy yet."
            : String(error),
        );
        setTasks((current) => current ?? []);
      }
      try {
        const read = await cachedRead(
          hostScope(c),
          "completions",
          () => api.listCompletions(c, PAGE_SIZE, 0),
          isOffline,
        );
        if (!isActive(c)) return;
        setCompletions(read.value);
        setHasMoreCompletions(read.value.length >= PAGE_SIZE);
      } catch (error) {
        if (!isActive(c)) return;
        if (!(error instanceof Offline)) setFlash((error as Error).message);
        setCompletions((current) => current ?? []);
      }
      await Promise.all([fetchSkillTree(c), fetchHostCaps(c)]);
    },
    [fetchHostCaps, fetchSkillTree, isActive],
  );

  const sync = useCallback(
    async (c: Connection) => {
      const result = await replay(c).catch((error: unknown) => {
        if (error instanceof ApiError && error.status === 401) {
          setRevoked(true);
          return null;
        }
        throw error;
      });
      if (!result) return;
      const notes: string[] = [];
      if (result.sent) notes.push(`Sent ${result.sent} saved check-in${result.sent === 1 ? "" : "s"}.`);
      for (const r of result.refused) notes.push(`“${r.item.taskTitle}” wasn't recorded: ${r.error}`);
      if (notes.length) setFlash(notes.join(" "));
      await refresh(c);
    },
    [refresh],
  );

  useEffect(() => {
    if (!tasks || !notificationsEnabled() || !platform.capabilities.localNotifications) return;
    const due = dueRoutines(tasks);
    for (const task of due) {
      if (alreadyNotified(task)) continue;
      platform
        .notify("Routine due", task.title)
        .then(() => markNotified(task))
        .catch(() => {});
    }
  }, [tasks]);

  useEffect(() => {
    if (!conn || (conn.auth === "passkey" && revoked)) return;
    sync(conn);
    const up = () => {
      setOnline(true);
      sync(conn);
    };
    const down = () => setOnline(false);
    window.addEventListener("online", up);
    window.addEventListener("offline", down);
    const timer = window.setInterval(() => {
      pending(conn).then((items) => {
        if (items.length) sync(conn);
      });
    }, 30000);
    return () => {
      window.removeEventListener("online", up);
      window.removeEventListener("offline", down);
      window.clearInterval(timer);
    };
  }, [conn, revoked, sync]);

  const handleCreditChange = useCallback(
    (nextCredit: CreditFilter) => {
      if (!conn) return;
      treeRead.current = { credit: nextCredit, fallback: credit };
      void fetchSkillTree(conn);
    },
    [conn, credit, fetchSkillTree],
  );

  const aura = useMemo(() => computeAtmaAura(skillTree), [skillTree]);

  const needsOwnerCount = useMemo(
    () => (completions ?? []).filter((c) => creditOf(c) === "needs_owner").length,
    [completions],
  );

  const navigate = useCallback((route: StudioRoute) => {
    setView({ name: route });
    setMobileRailOpen(false);
    setProfileMenuOpen(false);
  }, []);

  if (conn === undefined) return null;
  const passkeyLocked = Boolean(conn?.auth === "passkey" && revoked);
  if (conn === null || addingHostProfile || passkeyLocked) {
    return (
      <>
        {/* An app that can't pair may need exactly the update on offer, so show it here too. */}
        {desktopUpdate.visible && (
          <div className="fixed top-3 left-1/2 z-50 w-full max-w-xl -translate-x-1/2 px-4">
            <UpdateBanner update={desktopUpdate} />
          </div>
        )}
        <Pair
          suggested={addingHostProfile ? "" : suggestedBridge(window.location)}
          passkeyRequired={passkeyLocked}
          onForget={
            passkeyLocked
              ? () => {
                  void forgetDevice().then(() => {
                    setTasks(null);
                    setCompletions(null);
                    setSkillTree(null);
                    setQueued([]);
                    setFlash(null);
                    setRevoked(false);
                    setConn(null);
                  });
                }
              : undefined
          }
          onCancel={addingHostProfile ? () => setAddingHostProfile(false) : undefined}
          onPaired={async (paired) => {
            if (conn && conn.auth === "passkey" && conn.connectionId !== paired.connectionId) {
              throw new Error(
                "Sign in with the previous passkey to keep saved check-ins, or forget this browser's saved data first.",
              );
            }
            await saveConnection(paired);
            await reloadProfiles();
            setAddingHostProfile(false);
            setRevoked(false);
            setView({ name: !addingHostProfile && examLink ? "exams" : "tree" });
            setConn(paired);
          }}
        />
      </>
    );
  }

  const canManage = can(conn, "manage");
  const canCheckInPerm = can(conn, "check_in");
  const canConfirmPerm = can(conn, "confirm");

  async function signOut() {
    if (conn?.auth === "passkey") {
      await signOutPasskey().catch(() => {});
      setRevoked(true);
      return;
    }
    if (conn) {
      await api.logout(conn).catch(() => {});
    }
    await forgetDevice();
    await reloadProfiles();
    setTasks(null);
    setCompletions(null);
    setHasMoreCompletions(false);
    treeRead.current = { credit: "all" };
    setSkillTree(null);
    setHostCaps(null);
    setQueued([]);
    setSavedAt(null);
    setFlash(null);
    setDharmaDocked(false);
    setConn(null);
  }

  async function switchProfile(profileId: string) {
    try {
      await platform.setActiveProfile(profileId);
      const next = await loadConnection();
      await reloadProfiles();
      setProfileMenuOpen(false);
      if (next) {
        setTasks(null);
        setCompletions(null);
        treeRead.current = { credit: "all" };
        setSkillTree(null);
        setHostCaps(null);
        setQueued([]);
        setSavedAt(null);
        setRevoked(false);
        activeScopeRef.current = hostScope(next);
        setConn(next);
        setFlash(`Switched host to ${next.label || next.bridge}.`);
      }
    } catch (err) {
      setFlash(err instanceof Error ? err.message : "Could not switch host profile.");
    }
  }

  async function deleteProfile(profileId: string) {
    try {
      await platform.deleteProfile(profileId);
      await reloadProfiles();
      setFlash("Removed host profile.");
    } catch (err) {
      setFlash(err instanceof Error ? err.message : "Could not remove host profile.");
    }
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
    if (conn) await saveCached(hostScope(conn), "completions", next);
    setFlash(`Confirmed “${updated.task_title}”.`);
    if (conn) void fetchSkillTree(conn);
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
        return [...(cur ?? []), ...page.filter((c) => !existing.has(c.id))];
      });
      setHasMoreCompletions(page.length >= PAGE_SIZE);
    } catch (err) {
      setFlash(err instanceof Offline ? "Loading more history needs the bridge." : (err as Error).message);
    } finally {
      setLoadingMoreCompletions(false);
    }
  }

  const activeRoute: StudioRoute =
    view.name === "add" || view.name === "edit" || view.name === "complete" ? view.returnTo : view.name;

  const isTreeView = view.name === "tree";
  const isAtmaWorkspace = ["tree", "compass", "today", "history", "exams"].includes(activeRoute);
  const crumb = breadcrumbFor(view);

  const atmaNav: Array<{ id: StudioRoute; label: string; icon: typeof Trees }> = [
    { id: "tree", label: "Soul Tree", icon: Trees },
    { id: "compass", label: "Compass", icon: CompassIcon },
    { id: "today", label: "Dharma", icon: CheckCircle2 },
    { id: "history", label: "History", icon: Clock },
    { id: "exams", label: "Exams", icon: GraduationCap },
  ];

  const hostNav: Array<{ id: StudioRoute; label: string; icon: typeof Server }> = [
    { id: "host-overview", label: "Host Overview", icon: Server },
    { id: "host-jobs", label: "Jobs & Ledger", icon: Activity },
    { id: "plugins", label: "Plugins", icon: Plug },
    { id: "host-classifier", label: "Odin", icon: Cpu },
    { id: "settings", label: "Settings & Access", icon: SlidersHorizontal },
  ];

  const mobileBottomNav: Array<{ id: StudioRoute; label: string; icon: typeof Trees }> = [
    { id: "tree", label: "Tree", icon: Trees },
    { id: "today", label: "Dharma", icon: CheckCircle2 },
    { id: "history", label: "History", icon: Clock },
    { id: "host-overview", label: "Host", icon: Server },
  ];

  const renderRailContent = (compactIcons: boolean) => (
    <div className="flex h-full flex-col overflow-y-auto px-3 py-4">
      {/* Section: ATMA */}
      {!compactIcons && <div className="studio-cap px-2 pb-2">Atma</div>}
      <div className="space-y-0.5">
        {atmaNav.map(({ id, label, icon: Icon }) => {
          const active = activeRoute === id;
          return (
            <button
              key={id}
              type="button"
              data-active={active ? "true" : "false"}
              aria-current={active ? "page" : undefined}
              title={compactIcons ? label : undefined}
              onClick={() => navigate(id)}
              className={`studio-rail-item ${compactIcons ? "justify-center px-2" : ""}`}
            >
              <Icon className="h-4 w-4 shrink-0" aria-hidden="true" />
              {!compactIcons && <span className="truncate">{label}</span>}
              {id === "history" && needsOwnerCount > 0 && (
                <span
                  className="ml-auto h-2 w-2 shrink-0 rounded-full"
                  style={{ backgroundColor: "var(--accent-amber)" }}
                  title={`${needsOwnerCount} awaiting confirmation`}
                />
              )}
            </button>
          );
        })}
      </div>

      {/* Section: OMNI HOST */}
      {!compactIcons && <div className="studio-cap mt-6 px-2 pb-2">Omni Host</div>}
      <div
        className={`space-y-0.5 ${compactIcons ? "mt-4 border-t pt-4" : ""}`}
        style={compactIcons ? { borderColor: "var(--border-subtle)" } : undefined}
      >
        {hostNav.map(({ id, label, icon: Icon }) => {
          const active = activeRoute === id;
          return (
            <button
              key={id}
              type="button"
              data-active={active ? "true" : "false"}
              aria-current={active ? "page" : undefined}
              title={compactIcons ? label : undefined}
              onClick={() => navigate(id)}
              className={`studio-rail-item ${compactIcons ? "justify-center px-2" : ""}`}
            >
              <Icon className="h-4 w-4 shrink-0" aria-hidden="true" />
              {!compactIcons && <span className="truncate">{label}</span>}
            </button>
          );
        })}
      </div>

      {/* Footer Utilities */}
      <div className="mt-auto space-y-1 border-t pt-3" style={{ borderColor: "var(--border-subtle)" }}>
        <button
          type="button"
          onClick={() => setTheme((t) => (t === "dark" ? "light" : "dark"))}
          className={`studio-rail-item ${compactIcons ? "justify-center px-2" : ""}`}
          title={theme === "dark" ? "Switch to light mode" : "Switch to dark mode"}
        >
          {theme === "dark" ? (
            <Sun className="h-4 w-4 shrink-0" aria-hidden="true" />
          ) : (
            <Moon className="h-4 w-4 shrink-0" aria-hidden="true" />
          )}
          {!compactIcons && <span>{theme === "dark" ? "Light mode" : "Dark mode"}</span>}
        </button>

        <button
          type="button"
          onClick={() => setRailCollapsed((c) => !c)}
          className={`studio-rail-item hidden md:flex ${compactIcons ? "justify-center px-2" : ""}`}
          aria-label={compactIcons ? "Expand domain rail" : "Collapse domain rail"}
        >
          {compactIcons ? (
            <PanelLeftOpen className="h-4 w-4 shrink-0" aria-hidden="true" />
          ) : (
            <>
              <PanelLeftClose className="h-4 w-4 shrink-0" aria-hidden="true" />
              <span>Collapse rail</span>
            </>
          )}
        </button>
      </div>
    </div>
  );

  return (
    <div className="flex h-dvh flex-col overflow-hidden" style={{ background: "var(--bg-canvas)" }}>
      {/* 70px Omni Studio Header */}
      <header
        className="z-30 flex shrink-0 items-center justify-between gap-3 border-b px-4 sm:px-6"
        style={{
          height: "70px",
          background: "var(--bg-canvas)",
          borderColor: "var(--border-subtle)",
        }}
      >
        {/* Left: Mobile Menu + OMNI Wordmark + Active Breadcrumb */}
        <div className="flex min-w-0 items-center gap-3">
          <button
            type="button"
            className="inline-flex h-8 w-8 items-center justify-center rounded-md border md:hidden"
            style={{ borderColor: "var(--border-subtle)", color: "var(--ink-secondary)" }}
            aria-label="Open navigation menu"
            onClick={() => setMobileRailOpen(true)}
          >
            <Menu className="h-4 w-4" aria-hidden="true" />
          </button>

          <button
            type="button"
            onClick={() => navigate("tree")}
            className="flex shrink-0 items-center gap-2.5 text-left transition-opacity hover:opacity-90"
          >
            <svg
              width="24"
              height="24"
              viewBox="0 0 36 36"
              fill="none"
              style={{ color: "var(--lime)" }}
              aria-hidden="true"
            >
              <circle cx="18" cy="18" r="11" stroke="currentColor" strokeWidth="2.8" />
              <circle cx="18" cy="18" r="4.2" fill="currentColor" />
            </svg>
            <span
              className="font-display text-base font-bold tracking-[0.22em]"
              style={{ color: "var(--ink-primary)" }}
            >
              OMNI
            </span>
          </button>

          <span
            className="hidden h-4 w-px sm:inline-block"
            style={{ background: "var(--border-subtle)" }}
            aria-hidden="true"
          />

          <div className="hidden min-w-0 items-center gap-2 text-xs sm:flex">
            <span className="studio-cap">{crumb.section}</span>
            <span style={{ color: "var(--ink-muted)" }}>/</span>
            <span className="truncate font-medium" style={{ color: "var(--ink-primary)" }}>
              {crumb.page}
            </span>
          </div>
        </div>

        {/* Right: Multi-Host Profile (Desktop) + Compact Atma Aura + ⌘K + Atma Actions */}
        <div className="flex items-center gap-2">
          {platform.capabilities.multiHost && (
            <div className="relative hidden sm:block">
              <button
                type="button"
                className="sanctuary-btn-ghost px-2.5 py-1 text-xs"
                onClick={() => setProfileMenuOpen((o) => !o)}
                aria-expanded={profileMenuOpen}
                aria-label="Switch host profile"
              >
                <Server className="h-3.5 w-3.5" style={{ color: "var(--lime)" }} aria-hidden="true" />
                <span className="max-w-[9rem] truncate">{activeHostLabel(conn, hostCaps)}</span>
                <ChevronDown className="h-3 w-3 opacity-70" aria-hidden="true" />
              </button>

              {profileMenuOpen && (
                <div className="studio-dialog absolute right-0 z-50 mt-1.5 w-64 p-1.5">
                  <div className="studio-cap px-2.5 py-1.5">Host Profiles</div>
                  {profiles.map((p) => (
                    <button
                      key={p.id}
                      type="button"
                      onClick={() => void switchProfile(p.id)}
                      className="flex w-full items-center justify-between gap-2 rounded-md px-2.5 py-2 text-left text-xs transition-colors hover:bg-white/5"
                      style={{
                        background: p.is_active ? "var(--surface-active)" : "transparent",
                        color: p.is_active ? "var(--lime)" : "var(--ink-primary)",
                      }}
                    >
                      <span className="min-w-0 truncate">
                        <span className="block truncate font-medium">{p.label}</span>
                        <span
                          className="block truncate font-mono text-[10px]"
                          style={{ color: "var(--ink-muted)" }}
                        >
                          {p.bridge}
                        </span>
                      </span>
                      {p.is_active && <span className="font-mono text-[10px]">active</span>}
                    </button>
                  ))}
                  <div className="mt-1 border-t pt-1" style={{ borderColor: "var(--border-subtle)" }}>
                    <button
                      type="button"
                      onClick={() => {
                        setProfileMenuOpen(false);
                        setAddingHostProfile(true);
                      }}
                      className="flex w-full items-center gap-2 rounded-md px-2.5 py-2 text-xs font-medium transition-colors hover:bg-white/5"
                      style={{ color: "var(--lime)" }}
                    >
                      <Plus className="h-3.5 w-3.5" aria-hidden="true" />
                      Connect another host
                    </button>
                  </div>
                </div>
              )}
            </div>
          )}

          {/* Compact Live Atma Aura Pill */}
          <button
            type="button"
            onClick={() => navigate("tree")}
            title={aura.label}
            className="hidden items-center gap-2 rounded-md border px-2.5 py-1.5 text-xs transition-colors hover:opacity-90 lg:inline-flex"
            style={{
              background: "var(--surface-1)",
              borderColor: "var(--border-subtle)",
              color: "var(--ink-secondary)",
            }}
          >
            <span
              className="h-3.5 w-3.5 shrink-0 rounded-full"
              style={{
                background: aura.orbCss,
                boxShadow: aura.dormant ? undefined : `0 0 10px ${aura.primaryColor}80`,
              }}
              aria-hidden="true"
            />
            <span className="font-mono tabular-nums" style={{ color: "var(--ink-primary)" }}>
              {Math.round(skillTree?.points ?? 0)} pts
            </span>
          </button>

          {/* ⌘K Command Palette Trigger */}
          <button
            type="button"
            onClick={() => setCommandOpen(true)}
            aria-label="Open command palette"
            title="Commands (⌘K)"
            className="studio-kbd cursor-pointer transition-colors hover:border-[var(--lime)] hover:text-[var(--lime)]"
          >
            <Command className="h-3 w-3" aria-hidden="true" />
            <span>K</span>
          </button>

          {isTreeView && (
            <button
              type="button"
              aria-pressed={dharmaDocked}
              onClick={() => setDharmaDocked((open) => !open)}
              className="sanctuary-btn-ghost hidden px-2.5 py-1 text-xs md:inline-flex"
              style={
                dharmaDocked
                  ? {
                      background: "var(--surface-active)",
                      borderColor: "var(--lime)",
                      color: "var(--lime)",
                    }
                  : undefined
              }
            >
              <PanelRight className="h-3.5 w-3.5" aria-hidden="true" />
              <span>Today</span>
            </button>
          )}

          {isAtmaWorkspace && canManage && (
            <button
              type="button"
              className="sanctuary-btn-primary px-3 py-1 text-xs"
              onClick={() => setView({ name: "add", returnTo: isTreeView ? "tree" : "today" })}
            >
              <Plus className="h-3.5 w-3.5" aria-hidden="true" />
              <span>Add</span>
            </button>
          )}
        </div>
      </header>

      {/* Body Grid: Left Omni Domain Rail + Active Workspace */}
      <div className="relative flex min-h-0 flex-1 overflow-hidden">
        {/* Desktop Left Omni Domain Rail */}
        <nav
          aria-label="Main"
          className="hidden shrink-0 flex-col border-r md:flex"
          style={{
            width: railCollapsed ? "62px" : "224px",
            background: "var(--bg-canvas)",
            borderColor: "var(--border-subtle)",
            transition: "width 160ms ease",
          }}
        >
          {renderRailContent(railCollapsed)}
        </nav>

        {/* Mobile Slide-Over Domain Rail */}
        {mobileRailOpen && (
          <div className="fixed inset-0 z-50 flex md:hidden">
            <button
              type="button"
              aria-label="Close navigation overlay"
              className="fixed inset-0 border-0 p-0"
              style={{ background: "rgba(8, 9, 10, 0.72)", backdropFilter: "blur(6px)" }}
              onClick={() => setMobileRailOpen(false)}
            />
            <aside
              aria-label="Mobile domain rail"
              className="relative z-10 flex h-full w-64 flex-col border-r"
              style={{ background: "var(--bg-canvas)", borderColor: "var(--border-subtle)" }}
            >
              <div
                className="flex items-center justify-between border-b px-4"
                style={{ height: "70px", borderColor: "var(--border-subtle)" }}
              >
                <span
                  className="font-display text-sm font-bold tracking-[0.2em]"
                  style={{ color: "var(--lime)" }}
                >
                  OMNI
                </span>
                <button
                  type="button"
                  aria-label="Close navigation menu"
                  onClick={() => setMobileRailOpen(false)}
                  className="rounded p-1"
                  style={{ color: "var(--ink-muted)" }}
                >
                  <X className="h-4 w-4" aria-hidden="true" />
                </button>
              </div>
              <div className="min-h-0 flex-1">{renderRailContent(false)}</div>
            </aside>
          </div>
        )}

        {/* Active Workspace Pane */}
        <main
          className={
            isTreeView
              ? "relative flex min-h-0 min-w-0 flex-1 overflow-hidden"
              : "relative min-h-0 min-w-0 flex-1 overflow-y-auto"
          }
        >
          {/* Status / Revoked / Flash Banners */}
          {(!online || savedAt || revoked || flash || desktopUpdate.visible) && (
            <div
              className={
                isTreeView
                  ? "pointer-events-none absolute top-3 left-1/2 z-40 flex w-full max-w-xl -translate-x-1/2 flex-col gap-2 px-4"
                  : "mx-auto flex w-full max-w-5xl flex-col gap-2 px-5 pt-4"
              }
            >
              <UpdateBanner update={desktopUpdate} />

              {(!online || savedAt) && (
                <p
                  className="sanctuary-glass pointer-events-auto flex items-center gap-2 rounded-lg px-4 py-2.5 text-xs sm:text-sm"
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
                  className="sanctuary-glass pointer-events-auto flex flex-wrap items-center justify-between gap-2 rounded-lg px-4 py-2.5 text-sm"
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
                  className="sanctuary-glass pointer-events-auto flex items-center justify-between gap-3 rounded-lg px-4 py-2.5 text-sm"
                  role="status"
                  style={{
                    borderColor: "color-mix(in srgb, var(--lime) 40%, var(--border-subtle))",
                    color: "var(--ink-primary)",
                  }}
                >
                  <span>{flash}</span>
                  <button
                    type="button"
                    className="shrink-0 rounded p-1 transition-colors hover:opacity-80"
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

          {isTreeView && (
            <div className="flex h-full w-full min-w-0 flex-1 overflow-hidden pb-14 md:pb-0">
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
                  onTaskChanged={reclassified}
                  onAddTask={() => setView({ name: "add", returnTo: "tree" })}
                  pulseSignal={pulseSignal}
                  dharmaDocked={dharmaDocked}
                  jumpToNodeId={jumpToNodeId}
                  onJumpConsumed={() => setJumpToNodeId(null)}
                />
              </div>

              {dharmaDocked && (
                <aside
                  aria-label="Docked Today drawer"
                  className="hidden h-full w-[370px] shrink-0 flex-col border-l md:flex"
                  style={{ background: "var(--bg-canvas)", borderColor: "var(--border-subtle)" }}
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

          {view.name === "compass" && (
            <Compass
              conn={conn}
              canManage={canManage}
              skillTree={skillTree}
              onFlash={setFlash}
              onJumpToLeaf={(nodeId) => {
                setView({ name: "tree" });
                setJumpToNodeId(nodeId);
              }}
            />
          )}

          {view.name === "today" && (
            <>
              <Calendar
                key={hostScope(conn)}
                conn={conn}
                tasks={tasks}
                view={calendar}
                setView={setCalendar}
                onAdd={canManage ? (day) => setView({ name: "add", day, returnTo: "today" }) : undefined}
                onEdit={canManage ? (task) => setView({ name: "edit", task, returnTo: "today" }) : undefined}
                onComplete={
                  canCheckInPerm
                    ? (task) => setView({ name: "complete", task, returnTo: "today" })
                    : undefined
                }
                pending={queued.map((q) => q.taskId)}
              />
              {calendar.mode === "List" && (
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
            </>
          )}

          {view.name === "add" && (
            <TaskForm
              conn={conn}
              defaultDay={view.day}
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

          <ExamOfferDialog
            key={`offer:${hostScope(conn)}`}
            conn={conn}
            occupiedApp={sittingExam || commandOpen || ["add", "edit", "complete"].includes(view.name)}
            onFinished={() => void refresh(conn)}
            onLeft={() => setExamsRound((n) => n + 1)}
          />

          {view.name === "exams" && (
            <Exams
              requested={examLink}
              key={`${hostScope(conn)}:${examsRound}`}
              conn={conn}
              onFinished={() => void refresh(conn)}
              onSitting={setSittingExam}
            />
          )}

          {view.name === "raga" && <RagaDomain conn={conn} onFlash={setFlash} />}

          {view.name === "bhasa" && (
            <BhasaDomain conn={conn} tasks={tasks ?? []} onNavigate={navigate} onFlash={setFlash} />
          )}

          {view.name === "host-overview" && (
            <HostOverview
              conn={conn}
              capabilities={hostCaps ?? null}
              onNavigate={navigate}
              onDomainsChanged={() => void fetchHostCaps(conn)}
              onFlash={setFlash}
            />
          )}

          {view.name === "host-jobs" && <HostJobs conn={conn} onFlash={setFlash} />}

          {view.name === "plugins" && <Plugins conn={conn} canManage={canManage} onFlash={setFlash} />}

          {view.name === "host-classifier" && <HostClassifier conn={conn} onFlash={setFlash} />}

          {view.name === "settings" && (
            <Settings
              conn={conn}
              theme={theme}
              onThemeChange={setTheme}
              onSignOut={signOut}
              onFlash={setFlash}
              showPlugins={false}
              profiles={profiles}
              onSwitchProfile={(id) => void switchProfile(id)}
              onDeleteProfile={(id) => void deleteProfile(id)}
              onAddHostProfile={() => setAddingHostProfile(true)}
            />
          )}
        </main>
      </div>

      {/* Mobile Bottom Quick Bar (< 768px) */}
      <nav
        aria-label="Mobile navigation"
        className="fixed inset-x-0 bottom-0 z-30 grid grid-cols-4 border-t px-2 pt-1.5 pb-[max(0.45rem,env(safe-area-inset-bottom))] md:hidden"
        style={{ background: "var(--surface-glass-strong)", borderColor: "var(--border-subtle)" }}
      >
        {mobileBottomNav.map(({ id, label, icon: Icon }) => {
          const current = activeRoute === id;
          return (
            <button
              key={id}
              type="button"
              aria-current={current ? "page" : undefined}
              onClick={() => navigate(id)}
              className="flex flex-col items-center justify-center gap-0.5 rounded-md py-1.5 text-[11px] font-medium transition-colors"
              style={{ color: current ? "var(--lime)" : "var(--ink-muted)" }}
            >
              <Icon className="h-4 w-4" aria-hidden="true" />
              <span>{label}</span>
            </button>
          );
        })}
      </nav>

      {/* ⌘K Command Palette */}
      <CommandPalette
        open={commandOpen}
        onClose={() => setCommandOpen(false)}
        onNavigate={navigate}
        onAddTask={
          canManage ? () => setView({ name: "add", returnTo: isTreeView ? "tree" : "today" }) : undefined
        }
        onToggleTheme={() => setTheme((t) => (t === "dark" ? "light" : "dark"))}
        theme={theme}
        canManage={canManage}
        skillTree={skillTree}
        onJumpToLeaf={(nodeId) => {
          setView({ name: "tree" });
          setJumpToNodeId(nodeId);
        }}
        domains={[]}
      />
    </div>
  );
}
