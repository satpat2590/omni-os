// The app's only door to the bridge. Passkey sessions use a same-origin cookie managed by the
// browser. Other connections send their credential as a bearer header and nowhere else: never in a
// URL, never in a log, never in an error message.
// The app ships with its bridge (served at /app/ from the same checkout), so every route it
// calls exists; types come from that bridge's OpenAPI document.
import { platform } from "../platform";
import type { components } from "./schema";

type Schemas = components["schemas"];
export type CalendarItem = Schemas["CalendarItem"];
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
export type SkillTreeNodeDetail = Schemas["SkillTreeNodeDetail"];
export type SkillTreeActiveTask = Schemas["SkillTreeActiveTask"];
export type SkillTreeRecentCompletion = Schemas["SkillTreeRecentCompletion"];
export type CreditFilter = SkillTree["credit"];
export type PluginConfig = Schemas["PluginConfig"];
export type PluginConfigUpdateBody = Schemas["PluginConfigUpdateBody"];
export type PluginContract = Schemas["PluginContract"];
export type PluginHealthResult = Schemas["PluginHealthResult"];
export type Exam = Schemas["Exam"];
export type ExamSession = Schemas["ExamSession"];
export type ExamQuestion = Schemas["ExamQuestion"];
export type ExamStart = Schemas["ExamStart"];
export type ExamAnswer = Schemas["ExamAnswer"];
export type ExamOffer = Schemas["ExamOffer"];
export type AuthStatus = Schemas["AuthStatus"];
export type WebLoginResult = Schemas["WebLoginResult"];
export type WebUser = Schemas["WebUser"];
export type WebUserUpsertBody = Schemas["WebUserUpsertBody"];
export type ConnectionSummary = Schemas["ConnectionSummary"];
export type RevokedConnection = Schemas["RevokedConnection"];
export type CompassItem = Schemas["CompassItem"];
export type CompassSearchResponse = Schemas["CompassSearchResponse"];
export type CompassExploreResponse = Schemas["CompassExploreResponse"];
export type CompassBridgeResponse = Schemas["CompassBridgeResponse"];
export type CompassExploreBody = Schemas["CompassExploreBody"];
export type CompassBridgeBody = Schemas["CompassBridgeBody"];
export type Goal = Schemas["Goal"];
export type GoalAnchor = Schemas["GoalAnchor"];
export type GoalListResponse = Schemas["GoalListResponse"];
export type GoalCreateBody = Schemas["GoalCreateBody"];
export type GoalUpdateBody = Schemas["GoalUpdateBody"];
export type GoalAnchorsReplaceBody = Schemas["GoalAnchorsReplaceBody"];

export interface Connection {
  bridge: string;
  credential: string;
  connectionId: string;
  name: string;
  permissions: Permission[];
  username?: string;
  displayName?: string;
  role?: "owner" | "viewer";
  profileId?: string;
  label?: string;
  caFingerprint?: string;
  auth?: "passkey";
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

export interface RequestOptions {
  body?: unknown;
  idempotencyKey?: string;
  timeoutMs?: number;
  caFingerprint?: string | null;
  sameOriginSession?: boolean;
  expectedConnection?: string;
}

export async function requestBridge<T>(
  bridge: string,
  credential: string | null,
  method: string,
  path: string,
  options: RequestOptions = {},
): Promise<T> {
  const headers: Record<string, string> = { Accept: "application/json" };
  if (credential) headers.Authorization = `Bearer ${credential}`;
  if (options.expectedConnection) headers["X-Atma-Connection"] = options.expectedConnection;
  if (options.body !== undefined) headers["Content-Type"] = "application/json";
  if (options.idempotencyKey) headers["Idempotency-Key"] = options.idempotencyKey;
  let response: Awaited<ReturnType<typeof platform.fetchJson>>;
  try {
    response = await platform.fetchJson(bridge + path, {
      method,
      headers,
      body: options.body,
      timeoutMs: options.timeoutMs ?? 15000,
      caFingerprint: options.caFingerprint ?? null,
      credentials: options.sameOriginSession ? "same-origin" : "omit",
    });
  } catch {
    throw new Offline();
  }
  if (!response.ok) {
    let message = `The bridge answered ${response.status}.`;
    try {
      const body = JSON.parse(response.text) as { error?: unknown };
      if (typeof body.error === "string") message = body.error;
    } catch {
      // not JSON: keep the status message
    }
    throw new ApiError(response.status, message);
  }
  return JSON.parse(response.text) as T;
}

/** A stable id for one write. Retrying with the same id returns the first result. */
export function newRequestId(): string {
  if (typeof crypto.randomUUID === "function") return `app:${crypto.randomUUID()}`;
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return `app:${Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("")}`;
}

export interface ConnectOptions {
  caFingerprint?: string;
  label?: string;
}

export async function authStatus(bridgeInput: string, caFingerprint?: string): Promise<AuthStatus> {
  const bridge = normalizeBridge(bridgeInput);
  return requestBridge<AuthStatus>(bridge, null, "GET", "/api/auth/status", {
    timeoutMs: 6000,
    caFingerprint,
  });
}

export async function login(
  bridgeInput: string,
  username: string,
  password: string,
  device?: string,
  options?: ConnectOptions,
): Promise<Connection> {
  const bridge = normalizeBridge(bridgeInput);
  const res = await requestBridge<WebLoginResult>(bridge, null, "POST", "/api/auth/login", {
    body: {
      username: username.trim(),
      password,
      ...(device ? { device } : {}),
    },
    caFingerprint: options?.caFingerprint,
  });
  return {
    bridge,
    credential: res.credential,
    connectionId: res.connection_id,
    name: res.name,
    permissions: res.permissions as Permission[],
    username: res.username,
    displayName: res.display_name || undefined,
    role: res.role,
    ...(options?.label?.trim() ? { label: options.label.trim() } : {}),
    ...(options?.caFingerprint?.trim() ? { caFingerprint: options.caFingerprint.trim() } : {}),
  };
}

export async function pair(bridgeInput: string, code: string, options?: ConnectOptions): Promise<Connection> {
  const bridge = normalizeBridge(bridgeInput);
  const paired = await requestBridge<Paired>(bridge, null, "POST", "/api/pair", {
    body: { code: code.trim() },
    caFingerprint: options?.caFingerprint,
  });
  return {
    bridge,
    credential: paired.credential,
    connectionId: paired.connection_id,
    name: paired.name,
    permissions: paired.permissions as Permission[],
    ...(options?.label?.trim() ? { label: options.label.trim() } : {}),
    ...(options?.caFingerprint?.trim() ? { caFingerprint: options.caFingerprint.trim() } : {}),
  };
}

interface PasskeyOptions<T> {
  challenge_id: string;
  public_key: T;
}

const passkeysPath = "/api/passkeys";

type CreationOptionsJSON = Parameters<
  NonNullable<typeof PublicKeyCredential.parseCreationOptionsFromJSON>
>[0];
type RequestOptionsJSON = Parameters<NonNullable<typeof PublicKeyCredential.parseRequestOptionsFromJSON>>[0];

function passkeyApi() {
  const key = window.PublicKeyCredential;
  if (!key?.parseCreationOptionsFromJSON || !key.parseRequestOptionsFromJSON || !key.prototype.toJSON) {
    throw new Error("This browser doesn't support Atma passkeys. Open Atma in a current browser.");
  }
  return key;
}

export async function passkeysEnabled(): Promise<boolean> {
  const status = await requestBridge<{ enabled: boolean }>(window.location.origin, null, "GET", passkeysPath);
  return status.enabled;
}

export async function openPasskeySession(code?: string): Promise<Connection> {
  const key = passkeyApi();
  const bridge = window.location.origin;
  const base = `${passkeysPath}/${code === undefined ? "sign-in" : "register"}`;
  const options = await requestBridge<PasskeyOptions<CreationOptionsJSON | RequestOptionsJSON>>(
    bridge,
    null,
    "POST",
    `${base}/options`,
    { sameOriginSession: true },
  );
  const credential =
    code === undefined
      ? await navigator.credentials.get({
          publicKey: key.parseRequestOptionsFromJSON(options.public_key as RequestOptionsJSON),
        })
      : await navigator.credentials.create({
          publicKey: key.parseCreationOptionsFromJSON(options.public_key as CreationOptionsJSON),
        });
  if (!(credential instanceof PublicKeyCredential)) throw new Error("Passkey verification was cancelled.");
  const identity = await requestBridge<Identity>(bridge, null, "POST", `${base}/finish`, {
    body: { challenge_id: options.challenge_id, credential: credential.toJSON(), code },
    sameOriginSession: true,
  });
  return {
    bridge,
    credential: "",
    auth: "passkey",
    connectionId: identity.id,
    name: identity.name,
    permissions: identity.permissions,
  };
}

export async function signOutPasskey(): Promise<void> {
  await requestBridge(window.location.origin, null, "POST", `${passkeysPath}/sign-out`, {
    sameOriginSession: true,
  });
}

export function can(conn: Connection, permission: Permission): boolean {
  return conn.permissions.includes(permission);
}

const call = <T>(conn: Connection, method: string, path: string, options?: RequestOptions) =>
  requestBridge<T>(conn.bridge, conn.auth === "passkey" ? null : conn.credential, method, path, {
    ...options,
    caFingerprint: options?.caFingerprint ?? conn.caFingerprint,
    sameOriginSession: conn.auth === "passkey",
    expectedConnection: conn.auth === "passkey" ? conn.connectionId : undefined,
  });

export const api = {
  whoami: (conn: Connection) => call<Identity>(conn, "GET", "/api/whoami"),
  logout: (conn: Connection) => call<RevokedConnection>(conn, "POST", "/api/auth/logout"),
  listWebUsers: (conn: Connection) => call<WebUser[]>(conn, "GET", "/api/auth/users"),
  upsertWebUser: (conn: Connection, body: WebUserUpsertBody) =>
    call<WebUser>(conn, "POST", "/api/auth/users", { body }),
  disableWebUser: (conn: Connection, username: string) =>
    call<Schemas["DisabledWebUser"]>(conn, "POST", `/api/auth/users/${encodeURIComponent(username)}/disable`),
  listConnections: (conn: Connection) => call<ConnectionSummary[]>(conn, "GET", "/api/connections"),
  revokeConnection: (conn: Connection, connectionId: string) =>
    call<RevokedConnection>(conn, "POST", `/api/connections/${encodeURIComponent(connectionId)}/revoke`),
  calendar: (conn: Connection, start: string, days: number, zone: string) =>
    call<CalendarItem[]>(
      conn,
      "GET",
      `/api/calendar?start=${start}&days=${days}&timezone=${encodeURIComponent(zone)}`,
    ),
  createCalendarFeed: (conn: Connection, name: string) =>
    call<Schemas["CalendarFeed"]>(conn, "POST", "/api/calendar/feeds", { body: { name } }),
  listTasks: (conn: Connection) => call<Task[]>(conn, "GET", "/api/tasks"),
  createTask: (conn: Connection, task: NewTask, key: string) =>
    call<Task>(conn, "POST", "/api/tasks", { body: task, idempotencyKey: key }),
  updateTask: (conn: Connection, id: number, fields: TaskFields, key: string) =>
    call<Task>(conn, "PATCH", `/api/tasks/${id}`, { body: fields, idempotencyKey: key }),
  archiveTask: (conn: Connection, id: number, key: string) =>
    call<Task>(conn, "POST", `/api/tasks/${id}/archive`, { idempotencyKey: key }),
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
  getSkillTreeNode: (conn: Connection, tagId: number, credit: CreditFilter = "all", limit = 30) =>
    call<SkillTreeNodeDetail>(
      conn,
      "GET",
      `/api/skill-tree/nodes/${tagId}?credit=${encodeURIComponent(credit)}&limit=${limit}`,
    ),
  getSkillTreeCategory: (conn: Connection, category: string, credit: CreditFilter = "all", limit = 30) =>
    call<SkillTreeNodeDetail>(
      conn,
      "GET",
      `/api/skill-tree/categories/${encodeURIComponent(category)}?credit=${encodeURIComponent(credit)}&limit=${limit}`,
    ),
  listExams: (conn: Connection) => call<Exam[]>(conn, "GET", "/api/exams"),
  listExamOffers: (conn: Connection) => call<ExamOffer[]>(conn, "GET", "/api/exams/offers"),
  replyToExamOffer: (conn: Connection, id: string, body: Schemas["ExamOfferReply"]) =>
    call<Schemas["ExamOfferAnswer"]>(conn, "POST", `/api/exams/offers/${id}/reply`, { body }),
  startExam: (conn: Connection, body: ExamStart) =>
    call<ExamSession>(conn, "POST", "/api/exams/sessions", { body }),
  getExam: (conn: Connection, id: string) => call<ExamSession>(conn, "GET", `/api/exams/sessions/${id}`),
  answerExam: (conn: Connection, id: string, body: ExamAnswer) =>
    call<ExamSession>(conn, "POST", `/api/exams/sessions/${id}/answers`, { body }),
  stopExam: (conn: Connection, id: string) =>
    call<ExamSession>(conn, "POST", `/api/exams/sessions/${id}/stop`),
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
  compassSearch: (conn: Connection, query: string, limit = 10, category?: string) => {
    const params = new URLSearchParams({ q: query, limit: String(limit) });
    if (category) params.set("category", category);
    return call<CompassSearchResponse>(conn, "GET", `/api/compass/search?${params.toString()}`);
  },
  compassExplore: (conn: Connection, body: CompassExploreBody = {}) =>
    call<CompassExploreResponse>(conn, "POST", "/api/compass/explore", { body }),
  compassBridge: (conn: Connection, body: CompassBridgeBody) =>
    call<CompassBridgeResponse>(conn, "POST", "/api/compass/bridge", { body }),
  listGoals: (conn: Connection, status?: Goal["status"]) =>
    call<GoalListResponse>(
      conn,
      "GET",
      status ? `/api/goals?status=${encodeURIComponent(status)}` : "/api/goals",
    ),
  getGoal: (conn: Connection, goalId: number) => call<Goal>(conn, "GET", `/api/goals/${goalId}`),
  createGoal: (conn: Connection, body: GoalCreateBody) => call<Goal>(conn, "POST", "/api/goals", { body }),
  updateGoal: (conn: Connection, goalId: number, body: GoalUpdateBody) =>
    call<Goal>(conn, "PATCH", `/api/goals/${goalId}`, { body }),
  setGoalAnchors: (conn: Connection, goalId: number, body: GoalAnchorsReplaceBody) =>
    call<Goal>(conn, "PUT", `/api/goals/${goalId}/anchors`, { body }),
  deleteGoal: (conn: Connection, goalId: number) => call<Goal>(conn, "DELETE", `/api/goals/${goalId}`),
};
