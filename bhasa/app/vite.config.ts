import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";
import { parse } from "yaml";

function releaseVersion(): string {
  const fromEnv = process.env.OMNI_VERSION?.trim() ?? "";
  if (/^\d+\.\d+\.\d+$/.test(fromEnv)) return fromEnv;
  try {
    const pinned = readFileSync(new URL("../../VERSION", import.meta.url), "utf8").trim();
    return /^\d+\.\d+\.\d+$/.test(pinned) ? pinned : "";
  } catch {
    return "";
  }
}

// Match bhasa.engine.packs.compute_content_hash for the bundled starter packs.
function starter(id: string) {
  const pack = parse(readFileSync(new URL(`../packs/${id}/pack.yaml`, import.meta.url), "utf8"));
  const canonical = JSON.stringify(pack, (_, v) =>
    v && typeof v === "object" && !Array.isArray(v)
      ? Object.fromEntries(
          Object.keys(v)
            .sort()
            .map((k) => [k, v[k]]),
        )
      : v,
  );
  return {
    id,
    title: pack.title,
    hash: `sha256:${createHash("sha256").update(canonical).digest("hex")}`,
    items: pack.items.filter((item: { kind: string }) => ["vocab", "cloze", "passage"].includes(item.kind)),
  };
}

// base "./": the same dist/ works at /, mounted at /domains/bhasa/, and inside a Tauri 2 shell.
export default defineConfig({
  base: "./",
  define: {
    __STARTERS__: JSON.stringify(["ja", "hi"].map(starter)),
    __BHASA_VERSION__: JSON.stringify(releaseVersion() || "0.0.0"),
  },
  plugins: [tailwindcss(), react()],
  build: { outDir: "dist", sourcemap: false, target: "es2022" },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["./src/test-setup.ts"],
    include: ["src/**/*.test.{ts,tsx}"],
  },
});
