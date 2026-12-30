import { afterEach, describe, expect, it, vi } from "vitest";
import { bhasaApi } from "./api";
import { hostFetch } from "./transport";

const base64 = (bytes: number[]) => btoa(String.fromCharCode(...bytes));

function desktop(status: number, body: number[]) {
  const invoke = vi.fn().mockResolvedValue({ status, headers: {}, body_base64: base64(body) });
  window.__TAURI_INTERNALS__ = { invoke };
  return invoke;
}

afterEach(() => {
  window.__TAURI_INTERNALS__ = undefined;
  vi.unstubAllGlobals();
});

describe("hostFetch", () => {
  it("signs in through the native client and never the webview fetch", async () => {
    const webview = vi.fn();
    vi.stubGlobal("fetch", webview);
    const reply = { credential: "c", connection_id: "1", name: "n", permissions: [], username: "u" };
    const invoke = desktop(200, [...new TextEncoder().encode(JSON.stringify(reply))]);

    const conn = await bhasaApi.login("https://omni.example.test", "u", "p");

    expect(conn.credential).toBe("c");
    expect(webview).not.toHaveBeenCalled();
    expect(invoke).toHaveBeenCalledWith("bhasa_fetch", {
      req: expect.objectContaining({ url: "https://omni.example.test/api/auth/login", method: "POST" }),
    });
  });

  it("keeps binary bodies intact", async () => {
    desktop(200, [0, 159, 146, 150, 255]);
    const res = await hostFetch("https://omni.example.test/api/a.wav", { timeoutMs: 1000 });
    expect([...new Uint8Array(await res.arrayBuffer())]).toEqual([0, 159, 146, 150, 255]);
  });

  it("drops the reply when the caller has given up", async () => {
    desktop(200, []);
    const controller = new AbortController();
    const pending = hostFetch("https://omni.example.test/api/x", {
      timeoutMs: 1000,
      signal: controller.signal,
    });
    controller.abort();
    await expect(pending).rejects.toThrow();
  });
});
