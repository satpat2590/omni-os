import { isLocalConnection } from "./api";
import type { HostConnection } from "./storage";
import { hostFetch } from "./transport";

export async function loadPackAudio(conn: HostConnection, asset: string, signal: AbortSignal) {
  if (isLocalConnection(conn) || asset.startsWith("./")) {
    if (!/^\.\/packs\/[a-z0-9_-]+\/audio\/[a-z0-9_.-]+\.wav$/i.test(asset))
      throw new Error("Invalid pack audio");
    const response = await fetch(asset, { signal: signal });
    if (!response.ok) throw new Error();
    return response.blob();
  }
  const url = new URL(asset, conn.bridge);
  if (url.origin !== new URL(conn.bridge).origin || !url.pathname.startsWith("/api/bhasa/packs/"))
    throw new Error();
  const passkey = conn.auth === "passkey";
  const response = await hostFetch(url.href, {
    headers: passkey
      ? { "X-Atma-Connection": conn.connectionId }
      : { Authorization: `Bearer ${conn.credential}` },
    credentials: passkey ? "same-origin" : "omit",
    redirect: "error",
    cache: "no-store",
    signal: signal,
    timeoutMs: 12000,
  });
  if (!response.ok) throw new Error();
  return response.blob();
}
