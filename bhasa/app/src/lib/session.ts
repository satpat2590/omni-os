import type { DharmaTask } from "../components/StudyContext";
import {
  ApiError,
  type BhasaErrorProfile,
  type BhasaPackSummary,
  bhasaApi,
  callAuthed,
  OfflineError,
} from "./api";
import {
  deleteDesktopSecret,
  getLauncherHost,
  isTauriDesktop,
  loadDesktopSecret,
  saveDesktopSecret,
} from "./desktop";
import { bhasaKv, type HostConnection, readSameOriginOmniConnection } from "./storage";

export type SessionPhase = "loading" | "connected" | "unconfigured" | "offline" | "error";

export interface SessionState {
  phase: SessionPhase;
  mounted: boolean;
  desktop: boolean;
  launcherHostUrl: string | null;
  launcherError: string | null;
  connection: HostConnection | null;
  packs: BhasaPackSummary[];
  diagnostics: BhasaErrorProfile | null;
  dharmaTasks: DharmaTask[];
  error: string | null;
  cachedAt: string | null;
}

const CONNECTION_KEY = "connection";
export function isMountedInOmni(pathname = window.location.pathname): boolean {
  return pathname === "/domains/bhasa" || pathname.startsWith("/domains/bhasa/");
}

export async function detectConnection(): Promise<HostConnection | null> {
  const local = await bhasaKv.get<HostConnection>(CONNECTION_KEY);
  if (local?.bridge) {
    if (isTauriDesktop() && local.auth !== "passkey" && !local.credential) {
      const secret = await loadDesktopSecret();
      if (!secret) return null;
      return { ...local, credential: secret };
    }
    return local;
  }
  if (isMountedInOmni()) {
    const hostConn = await readSameOriginOmniConnection();
    if (hostConn) return hostConn;
  }
  return null;
}

export async function saveStandaloneConnection(conn: HostConnection): Promise<void> {
  if (isTauriDesktop() && conn.auth !== "passkey" && conn.credential) {
    await saveDesktopSecret(conn.credential);
    await bhasaKv.set(CONNECTION_KEY, { ...conn, credential: "" });
    return;
  }
  await bhasaKv.set(CONNECTION_KEY, conn);
}

export async function disconnectSession(): Promise<void> {
  if (isTauriDesktop()) {
    await deleteDesktopSecret().catch(() => undefined);
  }
  await bhasaKv.delete(CONNECTION_KEY);
}

export async function loadSessionState(): Promise<SessionState> {
  const mounted = isMountedInOmni();
  const desktop = isTauriDesktop();
  const [launcher, connection] = await Promise.all([
    getLauncherHost().catch(() => ({ host_url: null, error: null, launched_from_omni: false })),
    detectConnection(),
  ]);
  const scope = JSON.stringify([connection?.bridge, connection?.connectionId]);
  const PACKS_CACHE_KEY = `packs:${scope}`;
  const DIAG_CACHE_KEY = `diagnostics:${scope}`;
  const TASKS_CACHE_KEY = `dharma-tasks:${scope}`;
  const CACHED_AT_KEY = `cached:${scope}`;
  const [cachedPacks, cachedDiag, cachedTasks, cachedAt] = await Promise.all([
    bhasaKv.get<BhasaPackSummary[]>(PACKS_CACHE_KEY),
    bhasaKv.get<BhasaErrorProfile>(DIAG_CACHE_KEY),
    bhasaKv.get<DharmaTask[]>(TASKS_CACHE_KEY),
    bhasaKv.get<string>(CACHED_AT_KEY),
  ]);

  if (!connection) {
    return {
      phase: "unconfigured",
      mounted,
      desktop,
      launcherHostUrl: launcher.host_url,
      launcherError: launcher.error,
      connection: null,
      packs: cachedPacks ?? [],
      diagnostics: cachedDiag ?? null,
      dharmaTasks: cachedTasks ?? [],
      error: launcher.error,
      cachedAt: cachedAt ?? null,
    };
  }

  try {
    const [packs, diagnostics, dharmaTasks] = await Promise.all([
      bhasaApi.listPacks(connection),
      bhasaApi.getDiagnostics(connection).catch(() => null),
      callAuthed<unknown>(connection, "GET", "/api/tasks")
        .then((res) => (Array.isArray(res) ? (res as DharmaTask[]) : []))
        .catch(() => cachedTasks ?? []),
    ]);
    const nowIso = new Date().toISOString();
    await Promise.all([
      bhasaKv.set(PACKS_CACHE_KEY, packs),
      diagnostics ? bhasaKv.set(DIAG_CACHE_KEY, diagnostics) : Promise.resolve(),
      bhasaKv.set(TASKS_CACHE_KEY, dharmaTasks),
      bhasaKv.set(CACHED_AT_KEY, nowIso),
    ]);
    return {
      phase: "connected",
      mounted,
      desktop,
      launcherHostUrl: launcher.host_url,
      launcherError: launcher.error,
      connection,
      packs,
      diagnostics,
      dharmaTasks,
      error: null,
      cachedAt: nowIso,
    };
  } catch (err) {
    if (err instanceof OfflineError || (typeof navigator !== "undefined" && navigator.onLine === false)) {
      return {
        phase: "offline",
        mounted,
        desktop,
        launcherHostUrl: launcher.host_url,
        launcherError: launcher.error,
        connection,
        packs: cachedPacks ?? [],
        diagnostics: cachedDiag ?? null,
        dharmaTasks: cachedTasks ?? [],
        error: "Host unreachable. Showing locally cached packs.",
        cachedAt: cachedAt ?? null,
      };
    }
    if (err instanceof ApiError && (err.status === 401 || err.status === 403)) {
      await Promise.all(
        [PACKS_CACHE_KEY, DIAG_CACHE_KEY, TASKS_CACHE_KEY, CACHED_AT_KEY].map((key) => bhasaKv.delete(key)),
      );
      return {
        phase: "unconfigured",
        mounted,
        desktop,
        launcherHostUrl: launcher.host_url,
        launcherError: launcher.error,
        connection: null,
        packs: [],
        diagnostics: null,
        dharmaTasks: [],
        error: "Your host session expired. Sign in or pair again.",
        cachedAt: cachedAt ?? null,
      };
    }
    return {
      phase: "error",
      mounted,
      desktop,
      launcherHostUrl: launcher.host_url,
      launcherError: launcher.error,
      connection,
      packs: cachedPacks ?? [],
      diagnostics: cachedDiag ?? null,
      dharmaTasks: cachedTasks ?? [],
      error: err instanceof Error ? err.message : "Could not load Bhasa packs from host.",
      cachedAt: cachedAt ?? null,
    };
  }
}
