import { useCallback, useEffect, useState } from "react";
import {
  ApiError,
  api,
  type Completion,
  type Connection,
  can,
  Offline,
  type SkillTree,
  signOutPasskey,
  type Task,
} from "./api/client";
import { Complete } from "./screens/Complete";
import { History } from "./screens/History";
import { Pair } from "./screens/Pair";
import { Plugins } from "./screens/Plugins";
import { TaskForm } from "./screens/TaskForm";
import { Today } from "./screens/Today";
import { forgetDevice, loadConnection, saveConnection, suggestedBridge } from "./store/connection";
import { cachedRead, kv } from "./store/db";
import { type CheckInResult, pending, type QueuedCheckIn, replay } from "./store/queue";

type View =
  | { name: "today" }
  | { name: "add" }
  | { name: "edit"; task: Task }
  | { name: "complete"; task: Task }
  | { name: "history" }
  | { name: "plugins" }
  | { name: "settings" };

const isOffline = (error: unknown) => error instanceof Offline;

export function App() {
  const [conn, setConn] = useState<Connection | null | undefined>(undefined);
  const [view, setView] = useState<View>({ name: "today" });
  const [tasks, setTasks] = useState<Task[] | null>(null);
  const [completions, setCompletions] = useState<Completion[] | null>(null);
  const [skillTree, setSkillTree] = useState<SkillTree | null>(null);
  const [queued, setQueued] = useState<QueuedCheckIn[]>([]);
  const [savedAt, setSavedAt] = useState<string | null>(null);
  const [flash, setFlash] = useState<string | null>(null);
  const [revoked, setRevoked] = useState(false);
  const [online, setOnline] = useState(() => navigator.onLine);

  useEffect(() => {
    void loadConnection().then(async (saved) => {
      if (saved?.auth === "passkey") {
        // Check the browser session before rendering saved data on a fresh launch.
        try {
          const identity = await api.whoami(saved);
          if (identity.id !== saved.connectionId) setRevoked(true);
        } catch {
          setRevoked(true);
        }
      }
      setConn(saved ?? null);
    });
  }, []);

  const refresh = useCallback(async (c: Connection) => {
    setQueued(await pending());
    try {
      const read = await cachedRead("tasks", () => api.listTasks(c), isOffline);
      setTasks(read.value);
      setSavedAt(read.savedAt);
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) return setRevoked(true);
      setFlash(
        error instanceof Offline ? "Can't reach the bridge, and there is no saved copy yet." : String(error),
      );
      setTasks((current) => current ?? []);
    }
    try {
      const read = await cachedRead("completions", () => api.listCompletions(c), isOffline);
      setCompletions(read.value);
    } catch (error) {
      if (!(error instanceof Offline)) setFlash((error as Error).message);
      setCompletions((current) => current ?? []);
    }
    try {
      const read = await cachedRead("skillTree", () => api.getSkillTree(c), isOffline);
      setSkillTree(read.value);
    } catch {
      // Optional on older bridges or offline without cache
    }
  }, []);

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
      pending().then((items) => {
        if (items.length) sync(conn);
      });
    }, 30000);
    return () => {
      window.removeEventListener("online", up);
      window.removeEventListener("offline", down);
      window.clearInterval(timer);
    };
  }, [conn, revoked, sync]);

  async function forgetConnection() {
    await forgetDevice();
    setTasks(null);
    setCompletions(null);
    setSkillTree(null);
    setQueued([]);
    setFlash(null);
    setRevoked(false);
    setConn(null);
  }

  if (conn === undefined) return null;
  const locked = conn?.auth === "passkey" && revoked;
  if (conn === null || locked) {
    return (
      <Pair
        suggested={suggestedBridge(window.location)}
        passkeyRequired={locked}
        onForget={locked ? () => void forgetConnection() : undefined}
        onPaired={async (paired) => {
          if (conn && conn.connectionId !== paired.connectionId) {
            throw new Error(
              "Sign in with the previous passkey to keep saved check-ins, or forget this browser's saved data first.",
            );
          }
          await saveConnection(paired);
          setRevoked(false);
          setView({ name: "today" });
          setConn(paired);
        }}
      />
    );
  }

  async function unpair() {
    if (conn?.auth === "passkey") await endPasskeySession(true);
    else await forgetConnection();
  }

  async function endPasskeySession(forget = false) {
    try {
      await signOutPasskey();
      if (forget) await forgetConnection();
      else setRevoked(true);
    } catch (error) {
      setFlash((error as Error).message);
    }
  }

  function checkedIn(result: CheckInResult) {
    setFlash(
      result.status === "sent"
        ? result.receipt.message
        : "You're offline. The check-in is saved on this device and will be sent when you're back.",
    );
    setView({ name: "today" });
    if (conn) refresh(conn);
  }

  function saved(task: Task) {
    setFlash(view.name === "edit" ? `Saved “${task.title}”.` : `Added “${task.title}”.`);
    setView({ name: "today" });
    if (conn) refresh(conn);
  }

  async function confirmed(updated: Completion) {
    if (!Array.isArray(completions)) return;
    const next = completions.map((c) => (c.id === updated.id ? updated : c));
    setCompletions(next);
    await kv.set("cache:completions", { at: new Date().toISOString(), value: next });
    setFlash(`Confirmed “${updated.task_title}”.`);
  }

  const tab = (name: "today" | "history" | "plugins" | "settings", label: string) => (
    <button
      type="button"
      className={view.name === name ? "tab active" : "tab"}
      aria-current={view.name === name ? "page" : undefined}
      onClick={() => setView({ name } as View)}
    >
      {label}
    </button>
  );

  return (
    <div className="app">
      <header className="top">
        <span className="brand">Atma</span>
        <nav aria-label="Main">
          {tab("today", "Today")}
          {tab("history", "History")}
          {tab("plugins", "Plugins")}
          {tab("settings", "Settings")}
        </nav>
      </header>
      {(!online || savedAt) && (
        <p className="banner" role="status">
          {online ? "Can't reach the bridge." : "You're offline."}
          {savedAt && ` Showing what was saved ${new Date(savedAt).toLocaleString()}.`}
          {queued.length > 0 &&
            ` ${queued.length} check-in${queued.length === 1 ? "" : "s"} waiting to send.`}
        </p>
      )}
      {revoked && (
        <p className="banner error" role="alert">
          This device's connection was revoked.{" "}
          <button type="button" className="quiet" onClick={unpair}>
            Pair again
          </button>
        </p>
      )}
      {flash && (
        <p className="flash" role="status">
          {flash}{" "}
          <button type="button" className="quiet" aria-label="Dismiss" onClick={() => setFlash(null)}>
            ×
          </button>
        </p>
      )}
      <main>
        {view.name === "today" && (
          <Today
            tasks={tasks}
            queued={queued}
            canManage={can(conn, "manage")}
            canCheckInAtAll={can(conn, "check_in")}
            onAdd={() => setView({ name: "add" })}
            onEdit={(task) => setView({ name: "edit", task })}
            onComplete={(task) => setView({ name: "complete", task })}
          />
        )}
        {view.name === "add" && (
          <TaskForm conn={conn} onSaved={saved} onCancel={() => setView({ name: "today" })} />
        )}
        {view.name === "edit" && (
          <TaskForm
            conn={conn}
            task={view.task}
            onSaved={saved}
            onCancel={() => setView({ name: "today" })}
          />
        )}
        {view.name === "complete" && (
          <Complete
            conn={conn}
            task={view.task}
            onDone={checkedIn}
            onCancel={() => setView({ name: "today" })}
          />
        )}
        {view.name === "history" && (
          <History
            conn={conn}
            completions={completions}
            skillTree={skillTree}
            queued={queued}
            canConfirm={can(conn, "confirm")}
            onConfirmed={confirmed}
          />
        )}
        {view.name === "plugins" && (
          <Plugins conn={conn} canManage={can(conn, "manage")} onFlash={setFlash} />
        )}
        {view.name === "settings" && (
          <Settings conn={conn} onUnpair={unpair} onSignOut={() => void endPasskeySession()} />
        )}
      </main>
    </div>
  );
}

function Settings({
  conn,
  onUnpair,
  onSignOut,
}: {
  conn: Connection;
  onUnpair: () => void;
  onSignOut: () => void;
}) {
  const [sure, setSure] = useState(false);
  return (
    <section aria-labelledby="settings-title">
      <h1 id="settings-title">Settings</h1>
      <dl className="card facts">
        <dt>Connection</dt>
        <dd>{conn.name}</dd>
        <dt>Bridge</dt>
        <dd>{conn.bridge}</dd>
        <dt>Allowed to</dt>
        <dd>{conn.permissions.join(", ")}</dd>
      </dl>
      {conn.auth === "passkey" ? (
        <>
          <p className="muted">
            Sign out to lock the app and keep saved check-ins for your next sign-in. Forgetting this browser
            also clears its saved data. The owner can revoke the key from the bridge.
          </p>
          <button type="button" className="quiet" onClick={onSignOut}>
            Sign out
          </button>
        </>
      ) : (
        <p className="muted">
          Unpairing removes this device's credential, its saved copy and any check-ins not yet sent. The owner
          can also revoke the connection from the bridge.
        </p>
      )}
      {sure ? (
        <div className="row">
          <button type="button" className="danger" onClick={onUnpair}>
            {conn.auth === "passkey" ? "Yes, forget this browser" : "Yes, unpair"}
          </button>
          <button type="button" className="quiet" onClick={() => setSure(false)}>
            Keep it
          </button>
        </div>
      ) : (
        <button type="button" className="quiet" onClick={() => setSure(true)}>
          {conn.auth === "passkey" ? "Forget this browser" : "Unpair this device"}
        </button>
      )}
    </section>
  );
}
