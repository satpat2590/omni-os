import type { PlatformBridge } from "./bridge";
import { createTauriPlatformBridge, isTauriRuntime } from "./tauri";
import { createWebPlatformBridge } from "./web";

export type {
  DomainAppStatus,
  FetchJsonOptions,
  FetchJsonResponse,
  HostProfile,
  LaunchResult,
  PlatformBridge,
  PlatformCapabilities,
  UpdateStatus,
} from "./bridge";
export { defaultProfileLabel, deriveProfileId, sanitizeProfileId } from "./bridge";
export { createTauriPlatformBridge, isTauriRuntime } from "./tauri";
export { createWebPlatformBridge } from "./web";

let cachedBridge: PlatformBridge | null = null;
let testOverride: PlatformBridge | null = null;

/** Auto-detects Tauri 2 desktop vs browser once and caches the active PlatformBridge. */
export function getPlatform(): PlatformBridge {
  if (testOverride) return testOverride;
  if (!cachedBridge) {
    cachedBridge = isTauriRuntime() ? createTauriPlatformBridge() : createWebPlatformBridge();
  }
  return cachedBridge;
}

/** Singleton accessor for components and services. */
export const platform: PlatformBridge = new Proxy({} as PlatformBridge, {
  get(_target, prop, receiver) {
    const active = getPlatform();
    const value = Reflect.get(active, prop, receiver);
    return typeof value === "function" ? value.bind(active) : value;
  },
});

/** Test-only hook to inject a mock PlatformBridge or reset auto-detection. */
export function setPlatformForTest(bridge: PlatformBridge | null): void {
  testOverride = bridge;
  if (!bridge) {
    cachedBridge = null;
  }
}
