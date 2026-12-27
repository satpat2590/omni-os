import { ApiError, type Connection, requestBridge } from "./client";

/** This app's release, stamped from VERSION at build time (see vite.config.ts). */
export const CLIENT_VERSION: string = __OMNI_VERSION__;

export interface HostInstalledDomain {
  slug: string;
  name: string;
  builtin: boolean;
  has_web_view: boolean;
  desktop_bundle_id: string | null;
  app_url?: string | null;
  app_mounted?: boolean;
  status: string;
}

export interface HostCapabilities {
  api_version: number;
  release: string | null;
  commit: string | null;
  min_desktop_version: string;
  host_name?: string;
  host_platform?: string;
  capabilities: string[];
  installed_domains: HostInstalledDomain[];
}

export interface HostOverviewData {
  release: string | null;
  commit: string | null;
  web_build: string | null;
  web_stale: boolean | null;
  domains_count: number;
  jobs_count: number;
  plugins_enabled: number;
  monthly_spend_usd: number;
  recent_failures: number;
  database_ok: boolean;
  core_configured: boolean;
}

export interface HostDomain {
  slug: string;
  name: string;
  description: string;
  builtin: boolean;
  path: string | null;
  job_count: number;
  desktop_bundle_id: string | null;
  app_url?: string | null;
  app_mounted?: boolean;
  status: string;
}

export interface AddHostDomainBody {
  slug: string;
  name?: string;
  path?: string;
  description?: string;
}

export interface RemoveHostDomainResult {
  removed: boolean;
  slug: string;
}

export interface HostJob {
  name: string;
  domain: string;
  harness: string;
  schedule: string | null;
  monthly_usd: number | null;
  enabled: boolean;
  last_status: string | null;
  last_run_at: string | null;
}

export interface RunHostJobResult {
  name: string;
  status: string;
  run_id?: number | string | null;
  detail?: string | null;
}

export interface HostLedgerEntry {
  id: number | string;
  job_name: string;
  domain: string;
  status: string;
  started_at: string;
  finished_at: string | null;
  duration_ms: number | null;
  cost_usd: number | null;
  summary: string | null;
}

export type ClassifierMode = "static" | "local" | "hybrid" | "api";

export interface HostClassifierConfig {
  mode: ClassifierMode;
  provider: string;
  endpoint: string;
  model: string;
  max_calls_per_pass: number;
  share_growth_context: boolean;
  api_key_configured: boolean;
}

export interface UpdateHostClassifierBody {
  mode?: ClassifierMode;
  provider?: string;
  endpoint?: string;
  model?: string;
  max_calls_per_pass?: number;
  share_growth_context?: boolean;
  api_key?: string;
  clear_api_key?: boolean;
}

export interface RagaRecentPlay {
  track_name: string;
  artist_name: string;
  played_at: string;
}

export interface RagaTopArtist {
  name: string;
  plays: number;
}

export interface RagaSummary {
  available: boolean;
  configured: boolean;
  tracks_count: number;
  recent_plays: RagaRecentPlay[];
  top_artists: RagaTopArtist[];
  last_synced_at: string | null;
  desktop_bundle_id: string;
}

export interface BhasaPackSummary {
  pack_id: string;
  locale: string;
  version: string;
  title: string;
  item_count: number;
}

export interface BhasaReadinessHint {
  pack_id: string;
  level: string;
  total_items: number;
  stable_items: number;
  readiness_pct: number;
  ready_for_atma_exam: boolean;
  note: string;
}

export interface BhasaSummary {
  available: boolean;
  configured: boolean;
  packs_count: number;
  items_count: number;
  due_count: number;
  known_count: number;
  active_pins_count: number;
  sessions_count: number;
  packs: BhasaPackSummary[];
  exam_readiness_hint: BhasaReadinessHint[];
  last_session_at: string | null;
  desktop_bundle_id: string;
  app_url: string | null;
  app_mounted: boolean;
}

/** True when connected to an older bridge that does not expose `/api/host/*` yet. */
export function isHostApiUnsupported(error: unknown): boolean {
  return error instanceof ApiError && (error.status === 404 || error.status === 405 || error.status === 501);
}

/** Compare two dotted semantic versions (`a < b`). */
export function isVersionBelow(current: string, minimum: string): boolean {
  const parse = (v: string) =>
    v
      .trim()
      .replace(/^v/i, "")
      .split(".")
      .map((part) => Number.parseInt(part.replace(/[^0-9].*$/, ""), 10) || 0);
  const a = parse(current);
  const b = parse(minimum);
  const len = Math.max(a.length, b.length, 3);
  for (let i = 0; i < len; i += 1) {
    const av = a[i] ?? 0;
    const bv = b[i] ?? 0;
    if (av !== bv) return av < bv;
  }
  return false;
}

const callHost = <T>(conn: Connection, method: string, path: string, body?: unknown) =>
  requestBridge<T>(conn.bridge, conn.credential, method, path, {
    body,
    caFingerprint: conn.caFingerprint,
  });

export const FALLBACK_CAPABILITIES: HostCapabilities = {
  api_version: 0,
  release: "",
  commit: "",
  min_desktop_version: CLIENT_VERSION,
  host_name: "Omni Host",
  capabilities: ["atma"],
  installed_domains: [
    {
      slug: "atma",
      name: "Atma",
      builtin: true,
      has_web_view: true,
      desktop_bundle_id: null,
      status: "active",
    },
  ],
};

export const FALLBACK_RAGA_SUMMARY: RagaSummary = {
  available: false,
  configured: false,
  tracks_count: 0,
  recent_plays: [],
  top_artists: [],
  last_synced_at: null,
  desktop_bundle_id: "org.omnios.raga",
};

export const FALLBACK_BHASA_SUMMARY: BhasaSummary = {
  available: false,
  configured: false,
  packs_count: 0,
  items_count: 0,
  due_count: 0,
  known_count: 0,
  active_pins_count: 0,
  sessions_count: 0,
  packs: [],
  exam_readiness_hint: [],
  last_session_at: null,
  desktop_bundle_id: "org.omnios.bhasa",
  app_url: "/domains/bhasa/",
  app_mounted: false,
};

export const hostApi = {
  /** Fetches host capabilities; returns null if the bridge does not implement `/api/host/*`. */
  async getCapabilities(conn: Connection): Promise<HostCapabilities | null> {
    try {
      return await callHost<HostCapabilities>(conn, "GET", "/api/host/capabilities");
    } catch (error) {
      if (isHostApiUnsupported(error)) return null;
      throw error;
    }
  },

  async getOverview(conn: Connection): Promise<HostOverviewData | null> {
    try {
      return await callHost<HostOverviewData>(conn, "GET", "/api/host/overview");
    } catch (error) {
      if (isHostApiUnsupported(error)) return null;
      throw error;
    }
  },

  async listDomains(conn: Connection): Promise<HostDomain[] | null> {
    try {
      return await callHost<HostDomain[]>(conn, "GET", "/api/host/domains");
    } catch (error) {
      if (isHostApiUnsupported(error)) return null;
      throw error;
    }
  },

  addDomain: (conn: Connection, body: AddHostDomainBody) =>
    callHost<HostDomain>(conn, "POST", "/api/host/domains", body),

  removeDomain: (conn: Connection, slug: string) =>
    callHost<RemoveHostDomainResult>(conn, "DELETE", `/api/host/domains/${encodeURIComponent(slug)}`),

  async listJobs(conn: Connection): Promise<HostJob[] | null> {
    try {
      return await callHost<HostJob[]>(conn, "GET", "/api/host/jobs");
    } catch (error) {
      if (isHostApiUnsupported(error)) return null;
      throw error;
    }
  },

  runJob: (conn: Connection, name: string) =>
    callHost<RunHostJobResult>(conn, "POST", `/api/host/jobs/${encodeURIComponent(name)}/run`),

  async listLedger(conn: Connection, limit = 50): Promise<HostLedgerEntry[] | null> {
    const clamped = Math.max(1, Math.min(100, Math.round(limit)));
    try {
      return await callHost<HostLedgerEntry[]>(conn, "GET", `/api/host/ledger?limit=${clamped}`);
    } catch (error) {
      if (isHostApiUnsupported(error)) return null;
      throw error;
    }
  },

  async getClassifier(conn: Connection): Promise<HostClassifierConfig | null> {
    try {
      return await callHost<HostClassifierConfig>(conn, "GET", "/api/host/classifier");
    } catch (error) {
      if (isHostApiUnsupported(error)) return null;
      throw error;
    }
  },

  updateClassifier: (conn: Connection, body: UpdateHostClassifierBody) =>
    callHost<HostClassifierConfig>(conn, "PATCH", "/api/host/classifier", body),

  async getRagaSummary(conn: Connection): Promise<RagaSummary | null> {
    try {
      return await callHost<RagaSummary>(conn, "GET", "/api/host/domains/raga/summary");
    } catch (error) {
      if (isHostApiUnsupported(error)) return null;
      throw error;
    }
  },

  async getBhasaSummary(conn: Connection): Promise<BhasaSummary | null> {
    try {
      return await callHost<BhasaSummary>(conn, "GET", "/api/host/domains/bhasa/summary");
    } catch (error) {
      if (isHostApiUnsupported(error)) return null;
      throw error;
    }
  },
};
