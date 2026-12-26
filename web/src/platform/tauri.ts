import type { Connection, Permission } from "../api/client";
import { clearScope, hostScope, kv } from "../store/db";
import {
  type DomainAppStatus,
  defaultProfileLabel,
  deriveProfileId,
  type FetchJsonOptions,
  type FetchJsonResponse,
  type HostProfile,
  type LaunchResult,
  type PlatformBridge,
  sanitizeProfileId,
  type UpdateStatus,
} from "./bridge";

export type TauriInvokeFn = <T = unknown>(cmd: string, args?: Record<string, unknown>) => Promise<T>;

export interface TauriInternals {
  invoke: TauriInvokeFn;
}

declare global {
  interface Window {
    __TAURI_INTERNALS__?: TauriInternals;
  }
}

interface LanFetchRequest {
  url: string;
  method: string;
  headers?: Record<string, string>;
  body?: string;
  ca_fingerprint?: string;
  ca_pem?: string;
  timeout_ms?: number;
}

interface LanFetchResponse {
  status: number;
  headers: Record<string, string>;
  body: string;
}

export function getTauriInvoke(): TauriInvokeFn | null {
  if (typeof window === "undefined") return null;
  const invoke = window.__TAURI_INTERNALS__?.invoke;
  return typeof invoke === "function" ? invoke : null;
}

export function isTauriRuntime(): boolean {
  return getTauriInvoke() !== null;
}

const KEYCHAIN_UNAVAILABLE = "OS keychain is unavailable";

function mobileSecretKey(profileId: string): string {
  return `tauri-mobile-secret:${profileId}`;
}

async function readSecret(invoke: TauriInvokeFn, profileId: string): Promise<string | null> {
  try {
    return await invoke<string | null>("keychain_get_secret", { profileId });
  } catch (error) {
    if (!String(error).includes(KEYCHAIN_UNAVAILABLE)) throw error;
    return (await kv.get<string>(mobileSecretKey(profileId))) ?? null;
  }
}

async function writeSecret(invoke: TauriInvokeFn, profileId: string, secret: string): Promise<void> {
  try {
    await invoke<void>("keychain_set_secret", { profileId, secret });
  } catch (error) {
    if (!String(error).includes(KEYCHAIN_UNAVAILABLE)) throw error;
    await kv.set(mobileSecretKey(profileId), secret);
  }
}

async function deleteSecret(invoke: TauriInvokeFn, profileId: string): Promise<void> {
  // Mobile delete is a no-op Ok(()) because the secret lives in IndexedDB.
  // Always drop the fallback key, even when the keychain command succeeds.
  await kv.delete(mobileSecretKey(profileId)).catch(() => {});
  try {
    await invoke<void>("keychain_delete_secret", { profileId });
  } catch (error) {
    if (!String(error).includes(KEYCHAIN_UNAVAILABLE)) throw error;
  }
}

function profileToConnection(profile: HostProfile, credential: string): Connection {
  const role = profile.role === "owner" || profile.role === "viewer" ? profile.role : undefined;
  return {
    bridge: profile.bridge,
    credential,
    connectionId: profile.connection_id ?? profile.id,
    name: profile.username ? `desktop:${profile.username}` : profile.label,
    permissions: profile.permissions as Permission[],
    username: profile.username ?? undefined,
    displayName: profile.display_name ?? undefined,
    role,
    profileId: profile.id,
    label: profile.label,
    caFingerprint: profile.ca_fingerprint ?? undefined,
  };
}

export function createTauriPlatformBridge(invokeOverride?: TauriInvokeFn): PlatformBridge {
  const invoke: TauriInvokeFn = async (cmd, args) => {
    const fn = invokeOverride ?? getTauriInvoke();
    if (!fn) {
      throw new Error("Tauri runtime is unavailable.");
    }
    return fn(cmd, args);
  };

  return {
    runtime: "desktop",
    capabilities: {
      keychain: true,
      multiHost: true,
      nativeLauncher: true,
      pinnedLanCa: true,
      localNotifications: true,
    },

    async loadConnection(): Promise<Connection | undefined> {
      const profiles = await invoke<HostProfile[]>("profiles_list");
      const active = profiles.find((p) => p.is_active) ?? profiles[0];
      if (!active) return undefined;
      const secret = await readSecret(invoke, active.id);
      if (!secret) return undefined;
      return profileToConnection(active, secret);
    },

    async saveConnection(conn: Connection): Promise<void> {
      const profileId = conn.profileId
        ? sanitizeProfileId(conn.profileId)
        : deriveProfileId(conn.bridge, conn.username, conn.connectionId);

      // Desktop: OS keychain. Mobile scaffold: IndexedDB, never profiles.json.
      await writeSecret(invoke, profileId, conn.credential);

      const profile: HostProfile = {
        id: profileId,
        label: conn.label?.trim() || defaultProfileLabel(conn.bridge),
        bridge: conn.bridge,
        ca_fingerprint: conn.caFingerprint?.trim() || null,
        username: conn.username ?? null,
        display_name: conn.displayName ?? null,
        role: conn.role ?? null,
        connection_id: conn.connectionId,
        permissions: [...conn.permissions],
        is_active: true,
      };

      await invoke<HostProfile[]>("profiles_upsert", { profile });
      await invoke<HostProfile[]>("profiles_set_active", { profileId });
    },

    async forgetConnection(): Promise<void> {
      const profiles = await invoke<HostProfile[]>("profiles_list");
      const active = profiles.find((p) => p.is_active) ?? profiles[0];
      if (active) {
        await deleteSecret(invoke, active.id).catch(() => {});
        const remaining = await invoke<HostProfile[]>("profiles_delete", { profileId: active.id });
        // Only this host's offline copy and unsent check-ins: the other hosts keep theirs.
        if (!remaining.some((p) => hostScope(p) === hostScope(active))) {
          await clearScope(hostScope(active)).catch(() => {});
        }
      }
    },

    listProfiles: () => invoke<HostProfile[]>("profiles_list"),

    upsertProfile: (profile: HostProfile) => invoke<HostProfile[]>("profiles_upsert", { profile }),

    async deleteProfile(profileId: string): Promise<HostProfile[]> {
      const removed = (await invoke<HostProfile[]>("profiles_list")).find((p) => p.id === profileId);
      await deleteSecret(invoke, profileId).catch(() => {});
      const remaining = await invoke<HostProfile[]>("profiles_delete", { profileId });
      // Another profile on the same bridge and user shares the data, so keep it for that one.
      if (removed && !remaining.some((p) => hostScope(p) === hostScope(removed))) {
        await clearScope(hostScope(removed)).catch(() => {});
      }
      return remaining;
    },

    setActiveProfile: (profileId: string) => invoke<HostProfile[]>("profiles_set_active", { profileId }),

    // Every request goes through the shell's native client, pinned or not. The webview's own fetch
    // would be a cross-origin call from tauri://localhost (http://tauri.localhost on Windows), which
    // a bridge refuses unless ATMA_CORS_ORIGINS lists it, and it can't use a pinned CA at all.
    async fetchJson(url: string, options: FetchJsonOptions = {}): Promise<FetchJsonResponse> {
      const method = options.method ?? "GET";
      const headers: Record<string, string> = { Accept: "application/json", ...options.headers };
      const hasBody = options.body !== undefined;
      if (hasBody && !headers["Content-Type"]) {
        headers["Content-Type"] = "application/json";
      }

      const req: LanFetchRequest = {
        url,
        method,
        headers,
        ...(hasBody
          ? { body: typeof options.body === "string" ? options.body : JSON.stringify(options.body) }
          : {}),
        ...(options.caFingerprint?.trim() ? { ca_fingerprint: options.caFingerprint.trim() } : {}),
        ...(options.caPem?.trim() ? { ca_pem: options.caPem.trim() } : {}),
        ...(options.timeoutMs ? { timeout_ms: options.timeoutMs } : {}),
      };

      const res = await invoke<LanFetchResponse>("lan_fetch", { req });
      const normalizedHeaders: Record<string, string> = {};
      for (const [k, v] of Object.entries(res.headers ?? {})) {
        normalizedHeaders[k.toLowerCase()] = v;
      }
      return {
        ok: res.status >= 200 && res.status < 300,
        status: res.status,
        headers: normalizedHeaders,
        text: res.body,
      };
    },

    checkDomainApp: (bundleId: string) => invoke<DomainAppStatus>("check_domain_app", { bundleId }),

    launchDomainApp: (bundleId: string, hostUrl?: string) =>
      invoke<LaunchResult>("launch_domain_app", hostUrl ? { bundleId, hostUrl } : { bundleId }),

    checkForUpdate: () => invoke<UpdateStatus>("updater_check"),

    installUpdate: () => invoke<void>("updater_install"),

    notify: (title: string, body: string) => invoke<void>("notify_show", { title, body }),
  };
}
