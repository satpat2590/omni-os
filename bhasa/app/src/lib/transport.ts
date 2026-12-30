import { isTauriDesktop, tauriInvoke } from "./desktop";

export type HostRequest = Omit<RequestInit, "signal" | "headers" | "body"> & {
  headers?: Record<string, string>;
  body?: string;
  signal?: AbortSignal;
  timeoutMs: number;
};

interface NativeResponse {
  status: number;
  headers: Record<string, string>;
  body_base64: string;
}

/**
 * `fetch` for the Omni host. The desktop app goes through its native client (src-tauri/src/http.rs):
 * the webview's origin is not on a host's CORS allowlist. Browsers use `fetch`.
 */
export async function hostFetch(url: string, options: HostRequest): Promise<Response> {
  const { timeoutMs, signal, ...init } = options;
  if (!isTauriDesktop()) {
    const timeout = AbortSignal.timeout(timeoutMs);
    return fetch(url, { ...init, signal: signal ? AbortSignal.any([signal, timeout]) : timeout });
  }

  signal?.throwIfAborted();
  const reply = await tauriInvoke<NativeResponse>("bhasa_fetch", {
    req: {
      url,
      method: init.method ?? "GET",
      headers: init.headers ?? {},
      body: init.body,
      timeout_ms: timeoutMs,
    },
  });
  // The native request can't be cancelled; a caller that gave up must not see its reply.
  signal?.throwIfAborted();
  const bytes = Uint8Array.from(atob(reply.body_base64), (c) => c.charCodeAt(0));
  const empty = [204, 205, 304].includes(reply.status);
  return new Response(empty ? null : bytes, { status: reply.status, headers: reply.headers });
}
