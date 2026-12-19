import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import type { Plugin } from "vite";
import { defineConfig } from "vitest/config";

// The SHA the bridge reports as web_build. OMNI_WEB_BUILD is set by scripts/web_build.py; a
// hand-run `npm run build` falls back to this checkout's HEAD.
function gitBuildId(): string {
  const fromEnv = process.env.OMNI_WEB_BUILD?.trim().toLowerCase() ?? "";
  if (/^[0-9a-f]{40}$/.test(fromEnv)) return fromEnv;
  try {
    const sha = execFileSync("git", ["rev-parse", "HEAD"], { encoding: "utf8" }).trim().toLowerCase();
    return /^[0-9a-f]{40}$/.test(sha) ? sha : "";
  } catch {
    return "";
  }
}

// The Omni release (VERSION at the repo root). OMNI_VERSION wins, for builds outside a checkout.
function releaseVersion(): string {
  const fromEnv = process.env.OMNI_VERSION?.trim() ?? "";
  if (/^\d+\.\d+\.\d+$/.test(fromEnv)) return fromEnv;
  try {
    const pinned = readFileSync(new URL("../VERSION", import.meta.url), "utf8").trim();
    return /^\d+\.\d+\.\d+$/.test(pinned) ? pinned : "";
  } catch {
    return "";
  }
}

function omniBuildMeta(): Plugin {
  const commit = gitBuildId();
  const meta = commit ? `<meta name="omni-build" content="${commit}" />` : "";
  const version = releaseVersion();
  return {
    name: "omni-build-meta",
    transformIndexHtml(html) {
      if (!meta) return html;
      const existing = /<meta\s+name="omni-build"\s+content="[0-9a-f]{40}"\s*\/?>/i;
      if (existing.test(html)) return html.replace(existing, meta);
      return html.replace(/[ \t]*<\/head>/, `    ${meta}\n  </head>`);
    },
    generateBundle() {
      if (!commit) return;
      this.emitFile({
        type: "asset",
        fileName: "build.json",
        source: `${JSON.stringify(version ? { commit, version } : { commit })}\n`,
      });
    },
  };
}

// base "./": the same build runs at the bridge's /app/, on any other origin, and inside a Tauri shell.
export default defineConfig({
  base: "./",
  // The release this build belongs to: the desktop shell reports it to the host's version check.
  define: { __OMNI_VERSION__: JSON.stringify(releaseVersion() || "0.0.0") },
  plugins: [tailwindcss(), react(), omniBuildMeta()],
  build: { outDir: "dist", sourcemap: false, target: "es2022" },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["./src/test-setup.ts"],
    include: ["src/**/*.test.{ts,tsx}"],
  },
});
