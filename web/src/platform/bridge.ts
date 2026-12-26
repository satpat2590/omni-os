import type { Connection } from "../api/client";

export interface HostProfile {
  id: string;
  label: string;
  bridge: string;
  ca_fingerprint?: string | null;
  username?: string | null;
  display_name?: string | null;
  role?: string | null;
  connection_id?: string | null;
  permissions: string[];
  is_active: boolean;
}

export interface DomainAppStatus {
  installed: boolean;
  path: string | null;
  platform: string;
}

export interface LaunchResult {
  launched: boolean;
  detail: string | null;
}

/** What the desktop updater found. `configured` is false where the build can't update itself. */
export interface UpdateStatus {
  configured: boolean;
  current_version: string;
  available: { version: string; notes: string | null; date: string | null } | null;
}

export interface PlatformCapabilities {
  keychain: boolean;
  multiHost: boolean;
  nativeLauncher: boolean;
  pinnedLanCa: boolean;
  localNotifications: boolean;
}

export interface FetchJsonOptions {
  method?: string;
  headers?: Record<string, string>;
  body?: unknown;
  timeoutMs?: number;
  caFingerprint?: string | null;
  caPem?: string | null;
  credentials?: RequestCredentials;
}

export interface FetchJsonResponse {
  ok: boolean;
  status: number;
  headers: Record<string, string>;
  text: string;
}

export interface PlatformBridge {
  readonly runtime: "web" | "desktop";
  readonly capabilities: PlatformCapabilities;

  loadConnection(): Promise<Connection | undefined>;
  saveConnection(conn: Connection): Promise<void>;
  forgetConnection(): Promise<void>;

  listProfiles(): Promise<HostProfile[]>;
  upsertProfile(profile: HostProfile): Promise<HostProfile[]>;
  deleteProfile(profileId: string): Promise<HostProfile[]>;
  setActiveProfile(profileId: string): Promise<HostProfile[]>;

  fetchJson(url: string, options?: FetchJsonOptions): Promise<FetchJsonResponse>;

  checkDomainApp(bundleId: string): Promise<DomainAppStatus>;
  launchDomainApp(bundleId: string, hostUrl?: string): Promise<LaunchResult>;

  /** Ask the release endpoint for a newer signed build. Downloads nothing. */
  checkForUpdate(): Promise<UpdateStatus>;
  /** Download, verify and install the newer build, then restart into it. */
  installUpdate(): Promise<void>;

  /** Show a local OS notification for a due routine. No-ops when unsupported. */
  notify(title: string, body: string): Promise<void>;
}

/** Build a safe Tauri keychain/profile id: 1..64 chars of [a-zA-Z0-9_-]. */
export function sanitizeProfileId(raw: string): string {
  const cleaned = raw
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9_-]+/g, "-")
    .replace(/^-+|-+$/g, "");
  const clipped = cleaned.slice(0, 64);
  return clipped.length > 0 ? clipped : "omni-host";
}

export function deriveProfileId(bridge: string, username?: string, connectionId?: string): string {
  let host = bridge;
  try {
    host = new URL(bridge).host;
  } catch {
    // fallback to raw string
  }
  const suffix = username?.trim() || connectionId?.trim() || "default";
  return sanitizeProfileId(`${host}_${suffix}`);
}

export function defaultProfileLabel(bridge: string): string {
  try {
    return new URL(bridge).host;
  } catch {
    return bridge.trim() || "Omni Host";
  }
}
