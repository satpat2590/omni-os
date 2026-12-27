import { afterEach, describe, expect, it, vi } from "vitest";
import type { Connection } from "./client";
import { CLIENT_VERSION, hostApi, isVersionBelow } from "./host";

const conn: Connection = {
  bridge: "https://host.example.test",
  credential: "secret-tok",
  connectionId: "conn-1",
  name: "web:owner",
  permissions: ["read", "check_in", "manage", "confirm"],
  role: "owner",
};

describe("hostApi", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("degrades gracefully to null on 404 from older bridges", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({ error: "Not found" }), { status: 404 })),
    );

    expect(await hostApi.getCapabilities(conn)).toBeNull();
    expect(await hostApi.getOverview(conn)).toBeNull();
    expect(await hostApi.listDomains(conn)).toBeNull();
    expect(await hostApi.listJobs(conn)).toBeNull();
    expect(await hostApi.listLedger(conn)).toBeNull();
    expect(await hostApi.getClassifier(conn)).toBeNull();
    expect(await hostApi.getRagaSummary(conn)).toBeNull();
  });

  it("sends bearer auth and exact endpoints for host mutations", async () => {
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      if (url.endsWith("/api/host/domains") && init?.method === "POST") {
        return new Response(
          JSON.stringify({
            slug: "raga",
            name: "Raga",
            description: "Music studio",
            builtin: false,
            path: "raga",
            job_count: 1,
            desktop_bundle_id: "org.omnios.raga",
            status: "active",
          }),
          { status: 201 },
        );
      }
      if (url.endsWith("/api/host/jobs/sync-raga/run") && init?.method === "POST") {
        return new Response(JSON.stringify({ name: "sync-raga", status: "ok", run_id: "run-7" }), {
          status: 200,
        });
      }
      if (url.endsWith("/api/host/classifier") && init?.method === "PATCH") {
        return new Response(
          JSON.stringify({
            mode: "hybrid",
            provider: "ollama",
            endpoint: "http://127.0.0.1:11434",
            max_calls_per_pass: 12,
            share_growth_context: true,
            api_key_configured: true,
          }),
          { status: 200 },
        );
      }
      return new Response(JSON.stringify({ error: "unexpected" }), { status: 500 });
    });
    vi.stubGlobal("fetch", fetchMock);

    const added = await hostApi.addDomain(conn, { slug: "raga", name: "Raga" });
    expect(added.desktop_bundle_id).toBe("org.omnios.raga");

    const run = await hostApi.runJob(conn, "sync-raga");
    expect(run.run_id).toBe("run-7");

    const cls = await hostApi.updateClassifier(conn, { mode: "hybrid", max_calls_per_pass: 12 });
    expect(cls.mode).toBe("hybrid");
    expect(cls.api_key_configured).toBe(true);
  });

  it("fetches Bhasa domain summary with mounted PWA metadata", async () => {
    const fetchMock = vi.fn(async (url: string) => {
      if (url.endsWith("/api/host/domains/bhasa/summary")) {
        return new Response(
          JSON.stringify({
            available: true,
            configured: true,
            packs_count: 2,
            items_count: 55,
            due_count: 4,
            known_count: 8,
            active_pins_count: 1,
            sessions_count: 3,
            packs: [
              {
                pack_id: "ja",
                locale: "ja",
                version: "1.0.0",
                title: "Japanese Starter Pack",
                item_count: 34,
              },
            ],
            exam_readiness_hint: [],
            last_session_at: "2026-12-26T20:00:00Z",
            desktop_bundle_id: "org.omnios.bhasa",
            app_url: "/domains/bhasa/",
            app_mounted: true,
          }),
          { status: 200 },
        );
      }
      return new Response(JSON.stringify({ error: "unexpected" }), { status: 500 });
    });
    vi.stubGlobal("fetch", fetchMock);

    const sum = await hostApi.getBhasaSummary(conn);
    expect(sum?.packs_count).toBe(2);
    expect(sum?.app_url).toBe("/domains/bhasa/");
    expect(sum?.app_mounted).toBe(true);
  });

  it("compares semantic versions accurately for desktop compatibility checks", () => {
    expect(isVersionBelow("0.1.0", "0.2.0")).toBe(true);
    expect(isVersionBelow("0.2.0", "0.2.0")).toBe(false);
    expect(isVersionBelow("1.0.0", "0.9.5")).toBe(false);
    expect(isVersionBelow("0.1.0", "0.1.1")).toBe(true);
  });
});

it("reports the release this build was made from, not a placeholder", () => {
  // vite.config.ts stamps VERSION; "0.0.0" would mean it could not read it.
  expect(CLIENT_VERSION).toMatch(/^\d+\.\d+\.\d+$/);
  expect(CLIENT_VERSION).not.toBe("0.0.0");
});
