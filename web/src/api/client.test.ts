import { afterEach, describe, expect, it, vi } from "vitest";
import {
  ApiError,
  api,
  type Connection,
  newRequestId,
  normalizeBridge,
  Offline,
  pair,
  Unsupported,
} from "./client";

const conn: Connection = {
  bridge: "https://bridge.example.test:8766",
  credential: "secret-credential",
  connectionId: "c-1",
  name: "phone",
  permissions: ["read", "check_in"],
};

function reply(status: number, body: unknown) {
  return vi.fn(async () => new Response(JSON.stringify(body), { status }));
}

afterEach(() => vi.unstubAllGlobals());

describe("normalizeBridge", () => {
  it("accepts what the bridge prints and keeps the base", () => {
    expect(normalizeBridge("bridge.local:8766")).toBe("https://bridge.local:8766");
    expect(normalizeBridge(" https://bridge.local:8766/mcp ")).toBe("https://bridge.local:8766");
    expect(normalizeBridge("https://bridge.local:8766/api/")).toBe("https://bridge.local:8766");
    expect(normalizeBridge("https://bridge.local:8766/app/")).toBe("https://bridge.local:8766");
    expect(normalizeBridge("http://127.0.0.1:8765")).toBe("http://127.0.0.1:8765");
    expect(normalizeBridge("https://example.org/atma/mcp")).toBe("https://example.org/atma");
  });

  it("refuses plain http beyond this machine and anything carrying secrets", () => {
    expect(() => normalizeBridge("http://bridge.local:8766")).toThrow(/https/);
    expect(() => normalizeBridge("https://user:pw@bridge.local")).toThrow();
    expect(() => normalizeBridge("https://bridge.local/?token=x")).toThrow();
    expect(() => normalizeBridge("ftp://bridge.local")).toThrow();
    expect(() => normalizeBridge("")).toThrow();
  });
});

describe("requests", () => {
  it("sends the credential only as a bearer header, with the request id", async () => {
    const fetchMock = reply(200, { message: "Recorded 30 points", task_id: 4, points_earned: 30 });
    vi.stubGlobal("fetch", fetchMock);
    await api.completeTask(conn, 4, { notes: "done" }, "app:abc");
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("https://bridge.example.test:8766/api/tasks/4/complete");
    expect(url).not.toContain("secret");
    const headers = init.headers as Record<string, string>;
    expect(headers.Authorization).toBe("Bearer secret-credential");
    expect(headers["Idempotency-Key"]).toBe("app:abc");
    expect(init.credentials).toBe("omit");
    expect(JSON.parse(init.body as string)).toEqual({ notes: "done" });
  });

  it("pairs without a credential and keeps what the bridge issued", async () => {
    const fetchMock = reply(201, {
      connection_id: "c-9",
      name: "phone",
      permissions: ["read", "confirm"],
      credential: "fresh",
      rest_base: "https://b.local/api",
    });
    vi.stubGlobal("fetch", fetchMock);
    const paired = await pair("b.local", " abcde-fghjk ");
    expect(paired).toEqual({
      bridge: "https://b.local",
      credential: "fresh",
      connectionId: "c-9",
      name: "phone",
      permissions: ["read", "confirm"],
    });
    const [, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect((init.headers as Record<string, string>).Authorization).toBeUndefined();
    expect(JSON.parse(init.body as string)).toEqual({ code: "abcde-fghjk" });
  });

  it("reports the bridge's error, an older bridge, and no connection apart", async () => {
    vi.stubGlobal("fetch", reply(403, { error: "Connection lacks this permission" }));
    await expect(api.listTasks(conn)).rejects.toMatchObject({
      status: 403,
      message: "Connection lacks this permission",
    });
    vi.stubGlobal("fetch", reply(404, { detail: "Not Found" }));
    await expect(api.listTags(conn)).rejects.toBeInstanceOf(Unsupported);
    await expect(api.listTasks(conn)).rejects.not.toBeInstanceOf(Unsupported);
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        throw new TypeError("Failed to fetch");
      }),
    );
    await expect(api.listTasks(conn)).rejects.toBeInstanceOf(Offline);
  });

  it("knows which failures are worth retrying", () => {
    expect(new ApiError(503, "x").transient).toBe(true);
    expect(new ApiError(429, "x").transient).toBe(true);
    expect(new ApiError(409, "x").transient).toBe(false);
  });

  it("makes distinct request ids", () => {
    const a = newRequestId();
    expect(a).toMatch(/^app:/);
    expect(newRequestId()).not.toBe(a);
  });
});
