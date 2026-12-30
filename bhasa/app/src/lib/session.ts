import { ApiError, type BhasaErrorProfile, type BhasaPackSummary, bhasaApi, OfflineError } from "./api";
import { bhasaKv, clearBhasaStorage, type HostConnection, readSameOriginOmniConnection } from "./storage";

export type SessionPhase = "loading" | "connected" | "unconfigured" | "offline" | "error";

export interface SessionState {
  phase: SessionPhase;
  mounted: boolean;
  connection: HostConnection | null;
  packs: BhasaPackSummary[];
  diagnostics: BhasaErrorProfile | null;
  error: string | null;
  cachedAt: string | null;
}

const CONNECTION_KEY = "connection";
const PACKS_CACHE_KEY = "packs_cache";
const DIAG_CACHE_KEY = "diag_cache";
const CACHED_AT_KEY = "cached_at";

export function isMountedInOmni(pathname = window.location.pathname): boolean {
  return pathname === "/domains/bhasa" || pathname.startsWith("/domains/bhasa/");
}

export async function detectConnection(): Promise<HostConnection | null> {
  const local = await bhasaKv.get<HostConnection>(CONNECTION_KEY);
  if (local?.bridge) return local;
  if (isMountedInOmni()) {
    const hostConn = await readSameOriginOmniConnection();
    if (hostConn) return hostConn;
  }
  return null;
}

export async function saveStandaloneConnection(conn: HostConnection): Promise<void> {
  await bhasaKv.set(CONNECTION_KEY, conn);
}

export async function disconnectSession(): Promise<void> {
  await clearBhasaStorage();
}

export async function loadSessionState(): Promise<SessionState> {
  const mounted = isMountedInOmni();
  const [connection, cachedPacks, cachedDiag, cachedAt] = await Promise.all([
    detectConnection(),
    bhasaKv.get<BhasaPackSummary[]>(PACKS_CACHE_KEY),
    bhasaKv.get<BhasaErrorProfile>(DIAG_CACHE_KEY),
    bhasaKv.get<string>(CACHED_AT_KEY),
  ]);

  if (!connection) {
    return {
      phase: "unconfigured",
      mounted,
      connection: null,
      packs: cachedPacks ?? [],
      diagnostics: cachedDiag ?? null,
      error: null,
      cachedAt: cachedAt ?? null,
    };
  }

  try {
    const [packs, diagnostics] = await Promise.all([
      bhasaApi.listPacks(connection),
      bhasaApi.getDiagnostics(connection).catch(() => null),
    ]);
    const nowIso = new Date().toISOString();
    await Promise.all([
      bhasaKv.set(PACKS_CACHE_KEY, packs),
      diagnostics ? bhasaKv.set(DIAG_CACHE_KEY, diagnostics) : Promise.resolve(),
      bhasaKv.set(CACHED_AT_KEY, nowIso),
    ]);
    return {
      phase: "connected",
      mounted,
      connection,
      packs,
      diagnostics,
      error: null,
      cachedAt: nowIso,
    };
  } catch (err) {
    if (err instanceof OfflineError || (typeof navigator !== "undefined" && navigator.onLine === false)) {
      return {
        phase: "offline",
        mounted,
        connection,
        packs: cachedPacks ?? [],
        diagnostics: cachedDiag ?? null,
        error: "Host unreachable. Showing locally cached packs.",
        cachedAt: cachedAt ?? null,
      };
    }
    if (err instanceof ApiError && err.status === 401) {
      return {
        phase: "unconfigured",
        mounted,
        connection: null,
        packs: cachedPacks ?? [],
        diagnostics: cachedDiag ?? null,
        error: "Your host session expired. Sign in or pair again.",
        cachedAt: cachedAt ?? null,
      };
    }
    return {
      phase: "error",
      mounted,
      connection,
      packs: cachedPacks ?? [],
      diagnostics: cachedDiag ?? null,
      error: err instanceof Error ? err.message : "Could not load Bhasa packs from host.",
      cachedAt: cachedAt ?? null,
    };
  }
}
