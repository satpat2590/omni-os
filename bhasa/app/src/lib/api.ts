import { isTauriDesktop } from "./desktop";
import { handleLocalBhasaRequest } from "./localEngine";
import type { HostConnection } from "./storage";
import { hostFetch } from "./transport";

export const LOCAL_CONNECTION: HostConnection = {
  bridge: "local://bhasa",
  connectionId: "local",
  credential: "",
  name: "This device",
  permissions: ["read", "manage", "confirm"],
  source: "bhasa",
};

export function isLocalConnection(conn: HostConnection | null | undefined): boolean {
  return conn?.bridge === "local://bhasa";
}

export interface AuthStatus {
  password_enabled: boolean;
  passkeys_enabled?: boolean;
}

export interface BhasaPackSummary {
  pack_id: string;
  locale: string;
  version: string;
  title: string;
  content_hash: string;
  updated_at?: string;
  item_count: number;
}

export interface BhasaExamReadinessHint {
  pack_id: string;
  level: string;
  total_items: number;
  stable_items: number;
  learned_items?: number;
  readiness_pct: number;
  ready_for_atma_exam: boolean;
  note: string;
}

export interface BhasaErrorProfile {
  owner_id: string;
  pack_id: string | null;
  known_item_ids: string[];
  learned_item_ids?: string[];
  due_count: number;
  active_pins?: { pin_id: number; pack_id: string; target_id: string; reason: string }[];
  top_error_tags?: { pack_id: string; tag: string; count: number }[];
  exam_readiness_hint: BhasaExamReadinessHint[];
}

export interface BhasaIdentity {
  id: string;
  name: string;
  permissions: string[];
}

export class OfflineError extends Error {
  constructor(message = "Cannot reach the Omni host right now.") {
    super(message);
    this.name = "OfflineError";
  }
}

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

export function normalizeBridge(input: string): string {
  const trimmed = input.trim().replace(/\/+$/, "");
  if (!trimmed) throw new Error("Enter your Omni host URL.");
  const url = new URL(trimmed);
  if (url.protocol !== "https:" && url.protocol !== "http:") {
    throw new Error("Host URL must use http:// or https://.");
  }
  return url.origin;
}

async function requestJson<T>(
  bridge: string,
  path: string,
  options: {
    method?: string;
    credential?: string | null;
    sameOriginSession?: boolean;
    expectedConnection?: string;
    body?: unknown;
    timeoutMs?: number;
  } = {},
): Promise<T> {
  const headers: Record<string, string> = { Accept: "application/json" };
  if (options.credential) headers.Authorization = `Bearer ${options.credential}`;
  if (options.expectedConnection) headers["X-Atma-Connection"] = options.expectedConnection;
  if (options.body !== undefined) headers["Content-Type"] = "application/json";

  let res: Response;
  try {
    res = await hostFetch(bridge + path, {
      method: options.method ?? "GET",
      headers,
      body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
      cache: "no-store",
      credentials: options.sameOriginSession ? "same-origin" : "omit",
      referrerPolicy: "no-referrer",
      timeoutMs: options.timeoutMs ?? 12000,
    });
  } catch {
    throw new OfflineError();
  }

  const text = await res.text();
  if (!res.ok) {
    let message = `Host returned ${res.status}.`;
    try {
      const parsed = JSON.parse(text) as { error?: unknown; detail?: unknown };
      if (typeof parsed.error === "string") message = parsed.error;
      else if (typeof parsed.detail === "string") message = parsed.detail;
    } catch {
      // ignore non-JSON error bodies
    }
    throw new ApiError(res.status, message);
  }
  return JSON.parse(text) as T;
}

export function callAuthed<T>(
  conn: HostConnection,
  method: string,
  path: string,
  body?: unknown,
): Promise<T> {
  if (isLocalConnection(conn)) {
    return handleLocalBhasaRequest<T>(method, path, body);
  }
  return requestJson<T>(conn.bridge, path, {
    method,
    body,
    credential: conn.auth === "passkey" ? null : conn.credential,
    sameOriginSession: conn.auth === "passkey",
    expectedConnection: conn.auth === "passkey" ? conn.connectionId : undefined,
  });
}

export const bhasaApi = {
  authStatus: (bridge: string) =>
    requestJson<AuthStatus>(normalizeBridge(bridge), "/api/auth/status", { timeoutMs: 6000 }),

  login: async (
    bridgeInput: string,
    username: string,
    password: string,
    device = isTauriDesktop() ? "Bhasa desktop" : "Bhasa PWA",
  ): Promise<HostConnection> => {
    const bridge = normalizeBridge(bridgeInput);
    const res = await requestJson<{
      credential: string;
      connection_id: string;
      name: string;
      permissions: string[];
      username: string;
      display_name?: string;
    }>(bridge, "/api/auth/login", {
      method: "POST",
      body: { username: username.trim(), password, device },
    });
    return {
      bridge,
      credential: res.credential,
      connectionId: res.connection_id,
      name: res.name,
      permissions: res.permissions,
      auth: "bearer",
      username: res.username,
      displayName: res.display_name,
      source: "bhasa",
    };
  },

  pair: async (bridgeInput: string, code: string): Promise<HostConnection> => {
    const bridge = normalizeBridge(bridgeInput);
    const res = await requestJson<{
      credential: string;
      connection_id: string;
      name: string;
      permissions: string[];
    }>(bridge, "/api/pair", {
      method: "POST",
      body: { code: code.trim() },
    });
    return {
      bridge,
      credential: res.credential,
      connectionId: res.connection_id,
      name: res.name,
      permissions: res.permissions,
      auth: "bearer",
      source: "bhasa",
    };
  },

  whoami: (conn: HostConnection) => callAuthed<BhasaIdentity>(conn, "GET", "/api/whoami"),
  listPacks: (conn: HostConnection) => callAuthed<BhasaPackSummary[]>(conn, "GET", "/api/bhasa/packs"),
  getDiagnostics: (conn: HostConnection, packId?: string) =>
    callAuthed<BhasaErrorProfile>(
      conn,
      "GET",
      packId ? `/api/bhasa/diagnostics?pack=${encodeURIComponent(packId)}` : "/api/bhasa/diagnostics",
    ),
};
