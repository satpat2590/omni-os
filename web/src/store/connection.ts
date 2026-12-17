import type { Connection } from "../api/client";
import { platform } from "../platform";

export const loadConnection = () => platform.loadConnection();
export const saveConnection = (conn: Connection) => platform.saveConnection(conn);
/** Unpair this device: the credential, the offline copy and unsent check-ins are all removed. */
export const forgetDevice = () => platform.forgetConnection();

/** The bridge to suggest on the pairing screen: this origin, when the bridge itself served the app. */
export function suggestedBridge(location: Pick<Location, "origin" | "pathname" | "protocol">): string {
  if (location.protocol !== "http:" && location.protocol !== "https:") return "";
  return /\/app\/?(index\.html)?$/.test(location.pathname) ? location.origin : "";
}
