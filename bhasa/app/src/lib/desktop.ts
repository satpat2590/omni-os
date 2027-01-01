export interface LauncherHostInfo {
  host_url: string | null;
  error: string | null;
  launched_from_omni: boolean;
}

type TauriInvoke = <T>(cmd: string, args?: Record<string, unknown>) => Promise<T>;

declare global {
  interface Window {
    __TAURI_INTERNALS__?: {
      invoke?: TauriInvoke;
    };
  }
}

export function isTauriDesktop(): boolean {
  return typeof window !== "undefined" && typeof window.__TAURI_INTERNALS__?.invoke === "function";
}

export function tauriInvoke<T>(cmd: string, args?: Record<string, unknown>): Promise<T> {
  const invoke = window.__TAURI_INTERNALS__?.invoke;
  if (!invoke) {
    return Promise.reject(new Error("Tauri desktop runtime is not active"));
  }
  return invoke<T>(cmd, args);
}

const KEYCHAIN_ACCOUNT = "primary";

export async function getLauncherHost(): Promise<LauncherHostInfo> {
  if (!isTauriDesktop()) {
    return { host_url: null, error: null, launched_from_omni: false };
  }
  return tauriInvoke<LauncherHostInfo>("bhasa_launcher_host");
}

export async function validateDesktopBridgeOrigin(url: string): Promise<string> {
  if (!isTauriDesktop()) return url.trim().replace(/\/+$/, "");
  return tauriInvoke<string>("bhasa_validate_bridge_origin", { url });
}

export async function loadDesktopSecret(): Promise<string | null> {
  if (!isTauriDesktop()) return null;
  return tauriInvoke<string | null>("bhasa_keychain_get", { accountId: KEYCHAIN_ACCOUNT });
}

export async function saveDesktopSecret(secret: string): Promise<void> {
  if (!isTauriDesktop()) return;
  await tauriInvoke<void>("bhasa_keychain_set", { accountId: KEYCHAIN_ACCOUNT, secret });
}

export async function deleteDesktopSecret(): Promise<void> {
  if (!isTauriDesktop()) return;
  await tauriInvoke<void>("bhasa_keychain_delete", { accountId: KEYCHAIN_ACCOUNT });
}
