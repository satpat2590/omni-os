import type { Connection } from "../api/client";
import { clearAll, kv } from "../store/db";
import {
  type DomainAppStatus,
  defaultProfileLabel,
  deriveProfileId,
  type FetchJsonOptions,
  type FetchJsonResponse,
  type HostProfile,
  type LaunchResult,
  type PlatformBridge,
  type UpdateStatus,
} from "./bridge";

const CONNECTION_KEY = "connection";

function connectionToProfile(conn: Connection): HostProfile {
  return {
    id: conn.profileId ?? deriveProfileId(conn.bridge, conn.username, conn.connectionId),
    label: conn.label ?? defaultProfileLabel(conn.bridge),
    bridge: conn.bridge,
    ca_fingerprint: conn.caFingerprint ?? null,
    username: conn.username ?? null,
    display_name: conn.displayName ?? null,
    role: conn.role ?? null,
    connection_id: conn.connectionId,
    permissions: [...conn.permissions],
    is_active: true,
  };
}

export async function browserFetchJson(
  url: string,
  options: FetchJsonOptions = {},
): Promise<FetchJsonResponse> {
  const method = options.method ?? "GET";
  const headers: Record<string, string> = { Accept: "application/json", ...options.headers };
  const hasBody = options.body !== undefined;
  if (hasBody && !headers["Content-Type"]) {
    headers["Content-Type"] = "application/json";
  }
  const response = await fetch(url, {
    method,
    headers,
    body: hasBody
      ? typeof options.body === "string"
        ? options.body
        : JSON.stringify(options.body)
      : undefined,
    cache: "no-store",
    credentials: options.credentials ?? "omit",
    referrerPolicy: "no-referrer",
    signal: AbortSignal.timeout(options.timeoutMs ?? 15000),
  });
  const responseHeaders: Record<string, string> = {};
  response.headers.forEach((value, key) => {
    responseHeaders[key.toLowerCase()] = value;
  });
  return {
    ok: response.ok,
    status: response.status,
    headers: responseHeaders,
    text: await response.text(),
  };
}

export function createWebPlatformBridge(): PlatformBridge {
  return {
    runtime: "web",
    capabilities: {
      keychain: false,
      multiHost: false,
      nativeLauncher: false,
      pinnedLanCa: false,
      localNotifications: typeof Notification !== "undefined",
    },

    loadConnection: () => kv.get<Connection>(CONNECTION_KEY),

    saveConnection: (conn: Connection) => kv.set(CONNECTION_KEY, conn),

    forgetConnection: () => clearAll(),

    async listProfiles(): Promise<HostProfile[]> {
      const conn = await kv.get<Connection>(CONNECTION_KEY);
      return conn ? [connectionToProfile(conn)] : [];
    },

    async upsertProfile(profile: HostProfile): Promise<HostProfile[]> {
      const conn = await kv.get<Connection>(CONNECTION_KEY);
      if (conn) {
        await kv.set(CONNECTION_KEY, {
          ...conn,
          profileId: profile.id,
          label: profile.label,
          caFingerprint: profile.ca_fingerprint ?? undefined,
        } satisfies Connection);
      }
      return this.listProfiles();
    },

    async deleteProfile(_profileId: string): Promise<HostProfile[]> {
      await clearAll();
      return [];
    },

    async setActiveProfile(_profileId: string): Promise<HostProfile[]> {
      return this.listProfiles();
    },

    fetchJson: browserFetchJson,

    async checkDomainApp(_bundleId: string): Promise<DomainAppStatus> {
      return { installed: false, path: null, platform: "web" };
    },

    async launchDomainApp(_bundleId: string, _hostUrl?: string): Promise<LaunchResult> {
      return {
        launched: false,
        detail: "Native desktop apps can only be launched from Omni Desktop.",
      };
    },

    // The web app is the host's own build: it updates when the host deploys.
    async checkForUpdate(): Promise<UpdateStatus> {
      return { configured: false, current_version: __OMNI_VERSION__, available: null };
    },

    async installUpdate(): Promise<void> {
      throw new Error("The web app updates when its host deploys.");
    },

    async notify(title: string, body: string): Promise<void> {
      if (typeof Notification === "undefined") return;
      if (Notification.permission === "default") {
        await Notification.requestPermission();
      }
      if (Notification.permission === "granted") {
        new Notification(title, { body });
      }
    },
  };
}
