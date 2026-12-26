import type { Plugin } from "vite";
import { afterEach, describe, expect, it, vi } from "vitest";
import { omniBuildMeta } from "../vite.config";

const COMMIT = "0123456789abcdef0123456789abcdef01234567";

describe("omniBuildMeta", () => {
  afterEach(() => vi.unstubAllEnvs());

  it("emits the commit and release used for the bundle", () => {
    vi.stubEnv("OMNI_WEB_BUILD", COMMIT);
    vi.stubEnv("OMNI_VERSION", "9.8.7");
    const emitted: Record<string, string> = {};
    const plugin: Plugin = omniBuildMeta();
    const generateBundle = plugin.generateBundle as unknown as (this: unknown) => void;

    generateBundle.call({
      emitFile(file: { fileName: string; source: string }) {
        emitted[file.fileName] = file.source;
      },
    });

    expect(Object.keys(emitted)).toEqual(["build.json"]);
    expect(JSON.parse(emitted["build.json"] ?? "")).toEqual({ commit: COMMIT, release: "9.8.7" });
  });
});
