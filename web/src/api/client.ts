// The app's only door to the bridge. Every call goes through `request`, which adds the credential as
// a bearer header and nowhere else: never in a URL, never in a log, never in an error message.
// The app ships with its bridge (served at /app/ from the same checkout), so every route it
// calls exists; types come from that bridge's OpenAPI document.
import type { components } from "./schema";

type Schemas = components["schemas"];
export type Task = Schemas["Task"];
export type NewTask = Schemas["NewTask"];
export type TaskFields = Schemas["TaskFields"];
export type Reclassify = Omit<Schemas["ReclassifyBody"], "request_id">;
export type TreePath = Schemas["TreePath"];
export type CheckIn = Schemas["CheckIn"];
export type CompletionReceipt = Schemas["CheckInResult"];
export type Completion = Schemas["Completion"];
export type Confirmation = Schemas["Confirmation"];
export type Preview = Schemas["Preview"];
export type Suggestion = Schemas["Suggestion"];
export type Tag = Schemas["Tag"];
export type Paired = Schemas["Paired"];
export type Identity = Schemas["Identity"];
export type Permission = Identity["permissions"][number];
export type SkillTree = Schemas["SkillTree"];
export type SkillTreeNode = Schemas["SkillTreeNode"];
export type CreditFilter = SkillTree["credit"];
export type PluginConfig = Schemas["PluginConfig"];
export type PluginConfigUpdateBody = Schemas["PluginConfigUpdateBody"];
export type PluginContract = Schemas["PluginContract"];
export type PluginHealthResult = Schemas["PluginHealthResult"];

export interface Connection {
  bridge: string;
  credential: string;
  connectionId: string;
  name: string;
  permissions: Permission[];
}

/** The bridge answered with an error. */
export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
    this.name = "ApiError";
  }

  /** Worth retrying later with the same request id: the bridge was busy or failed, not the request. */
  get transient(): boolean {
    return this.status === 408 || this.status === 429 || this.status >= 500;
  }
}

/** The bridge could not be reached: offline, wrong address, or a certificate this device doesn't trust. */
export class Offline extends Error {
  constructor() {
    super("Can't reach the bridge.");
    this.name = "Offline";
  }
}

/**
 * The bridge's base URL from what the owner typed: a host, a URL, or any URL the bridge printed
 * (…/mcp, …/api, …/app/). Anything carrying a user, query or fragment is refused.
 */
export function normalizeBridge(input: string): string {
  let text = input.trim();
  if (!text) throw new Error("Enter the bridge address.");
  if (!/^[a-z][a-z0-9+.-]*:\/\//i.test(text)) text = `https://${text}`;
  let url: URL;
  try {
    url = new URL(text);
  } catch {
    throw new Error("That isn't a valid address.");
  }
  if (url.protocol !== "https:" && url.protocol !== "http:") throw new Error("Use an https:// address.");
  if (url.username || url.password || url.search || url.hash) {
    throw new Error("Enter just the bridge address, without a user, query or fragment.");
  }
  const loopback = ["localhost", "127.0.0.1", "[::1]"].includes(url.hostname);
  if (url.protocol === "http:" && !loopback) throw new Error("A bridge on another machine uses https://.");
  const path = url.pathname.replace(/\/+$/, "").replace(/\/(mcp|api|app)$/, "");
  return `${url.origin}${path}`;
}

interface Options {
  body?: unknown;
  idempotencyKey?: string;
  timeoutMs?: number;
}

async function request<T>(
  bridge: string,
  credential: string | null,
  method: string,
  path: string,
  options: Options = {},
): Promise<T> {
  const headers: Record<string, string> = { Accept: "application/json" };
  if (credential) headers.Authorization = `Bearer ${credential}`;
  if (options.body !== undefined) headers["Content-Type"] = "application/json";
  if (options.idempotencyKey) headers["Idempotency-Key"] = options.idempotencyKey;
  let response: Response;
  try {
    response = await fetch(bridge + path, {
      method,
      headers,
      body: options.body === undefined ? undefined : JSON.stringify(options.body),
      cache: "no-store",
      credentials: "omit",
      referrerPolicy: "no-referrer",
      signal: AbortSignal.timeout(options.timeoutMs ?? 15000),
    });
  } catch {
    throw new Offline();
  }
  if (!response.ok) {
    let message = `The bridge answered ${response.status}.`;
    try {
      const body = (await response.json()) as { error?: unknown };
      if (typeof body.error === "string") message = body.error;
    } catch {
      // not JSON: keep the status message
    }
    throw new ApiError(response.status, message);
  }
  return (await response.json()) as T;
}

/** A stable id for one write. Retrying with the same id returns the first result. */
export function newRequestId(): string {
  if (typeof crypto.randomUUID === "function") return `app:${crypto.randomUUID()}`;
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return `app:${Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("")}`;
}

export async function pair(bridgeInput: string, code: string): Promise<Connection> {
  const bridge = normalizeBridge(bridgeInput);
  const paired = await request<Paired>(bridge, null, "POST", "/api/pair", { body: { code: code.trim() } });
  return {
    bridge,
    credential: paired.credential,
    connectionId: paired.connection_id,
    name: paired.name,
    permissions: paired.permissions as Permission[],
  };
}

export function can(conn: Connection, permission: Permission): boolean {
  return conn.permissions.includes(permission);
}

const call = <T>(conn: Connection, method: string, path: string, options?: Options) =>
  request<T>(conn.bridge, conn.credential, method, path, options);

export const api = {
  whoami: (conn: Connection) => call<Identity>(conn, "GET", "/api/whoami"),
  listTasks: (conn: Connection) => call<Task[]>(conn, "GET", "/api/tasks"),
  createTask: (conn: Connection, task: NewTask, key: string) =>
    call<Task>(conn, "POST", "/api/tasks", { body: task, idempotencyKey: key }),
  updateTask: (conn: Connection, id: number, fields: TaskFields, key: string) =>
    call<Task>(conn, "PATCH", `/api/tasks/${id}`, { body: fields, idempotencyKey: key }),
  getTask: (conn: Connection, id: number) => call<Task>(conn, "GET", `/api/tasks/${id}`),
  /** Set, clear or re-suggest a task's Soul Tree node. Archived (completed) tasks too. */
  reclassifyTask: (conn: Connection, id: number, change: Reclassify, key: string) =>
    call<Task>(conn, "POST", `/api/tasks/${id}/classification`, { body: change, idempotencyKey: key }),
  completeTask: (conn: Connection, id: number, checkIn: CheckIn, key: string) =>
    call<CompletionReceipt>(conn, "POST", `/api/tasks/${id}/complete`, {
      body: checkIn,
      idempotencyKey: key,
    }),
  preview: (conn: Connection, title: string) =>
    call<Preview>(conn, "GET", `/api/preview?title=${encodeURIComponent(title)}`),
  listTags: (conn: Connection) => call<Tag[]>(conn, "GET", "/api/tags"),
  listCompletions: (conn: Connection, limit = 50, offset = 0) =>
    call<Completion[]>(conn, "GET", `/api/completions?limit=${limit}&offset=${offset}`),
  confirm: (conn: Connection, completionId: number, key: string) =>
    call<Confirmation>(conn, "POST", `/api/completions/${completionId}/confirm`, { idempotencyKey: key }),
  getSkillTree: (conn: Connection, credit: CreditFilter = "all") =>
    call<SkillTree>(conn, "GET", `/api/skill-tree?credit=${encodeURIComponent(credit)}`),
  listPlugins: (conn: Connection) => call<PluginConfig[]>(conn, "GET", "/api/plugins"),
  listPluginContracts: (conn: Connection) => call<PluginContract[]>(conn, "GET", "/api/plugins/contracts"),
  configurePlugin: (conn: Connection, pluginId: string, body: PluginConfigUpdateBody) =>
    call<PluginConfig>(conn, "PUT", `/api/plugins/${encodeURIComponent(pluginId)}/config`, { body }),
  enablePlugin: (conn: Connection, pluginId: string) =>
    call<PluginConfig>(conn, "POST", `/api/plugins/${encodeURIComponent(pluginId)}/enable`),
  disablePlugin: (conn: Connection, pluginId: string) =>
    call<PluginConfig>(conn, "POST", `/api/plugins/${encodeURIComponent(pluginId)}/disable`),
  checkPluginHealth: (conn: Connection, pluginId: string) =>
    call<PluginHealthResult>(conn, "POST", `/api/plugins/${encodeURIComponent(pluginId)}/health`),
};
