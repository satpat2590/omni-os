import { createHash } from "node:crypto";
import { copyFileSync, existsSync, mkdirSync, readdirSync, readFileSync } from "node:fs";
import { basename, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import type { Plugin } from "vite";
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

function discoverStarterIds(): string[] {
  const packsDir = new URL("../packs", import.meta.url);
  const found = readdirSync(packsDir, { withFileTypes: true })
    .filter((d) => d.isDirectory() && existsSync(new URL(`../packs/${d.name}/pack.yaml`, import.meta.url)))
    .map((d) => d.name);
  const priority = ["ja", "hi"];
  return [
    ...priority.filter((id) => found.includes(id)),
    ...found.filter((id) => !priority.includes(id)).sort(),
  ];
}

// Match bhasa.engine.packs.compute_content_hash for all bundled language roadmaps.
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
  const native = pack.language?.native_name ? ` · ${pack.language.native_name}` : "";
  const baseName = pack.language?.name || pack.title;
  return {
    id,
    title: `${baseName}${native}`,
    hash: `sha256:${createHash("sha256").update(canonical).digest("hex")}`,
    items: pack.items.filter((item: { kind: string }) => ["vocab", "cloze", "passage"].includes(item.kind)),
  };
}

// Generated from bhasa.engine.morphology by `bhasa packs forms`, so offline answers match the host's.
function offlineForms(id: string): Record<string, unknown[]> {
  const file = new URL(`../packs/${id}/forms.json`, import.meta.url);
  return existsSync(file) ? JSON.parse(readFileSync(file, "utf8")) : {};
}

function bundledPack(id: string) {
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
  const contentHash = `sha256:${createHash("sha256").update(canonical).digest("hex")}`;
  const forms = offlineForms(id);
  return {
    pack_id: String(pack.pack_id ?? id),
    locale: String(pack.locale ?? id),
    version: String(pack.version ?? "1.1.0"),
    title: String(pack.language?.name ?? pack.title ?? id),
    content_hash: contentHash,
    manifest: {
      levels: pack.levels ?? [],
      scripts: pack.scripts ?? [],
      description: pack.description ?? "",
      language: pack.language ?? {},
      roadmap: pack.roadmap ?? [],
    },
    items: (pack.items ?? []).map(
      (item: {
        item_id: string;
        kind: string;
        level?: string;
        soul_tree_node?: string | null;
        payload?: Record<string, unknown>;
      }) => ({
        item_id: item.item_id,
        kind: item.kind,
        level: item.level ?? "core",
        soul_tree_node: item.soul_tree_node ?? null,
        asset_url:
          typeof item.payload?.audio_file === "string"
            ? `./packs/${id}/${item.payload.audio_file}`
            : undefined,
        payload: forms[item.item_id] ? { ...item.payload, forms: forms[item.item_id] } : (item.payload ?? {}),
      }),
    ),
  };
}

function bhasaAudioAssets(): Plugin {
  const packsRoot = fileURLToPath(new URL("../packs", import.meta.url));
  return {
    name: "bhasa-audio-assets",
    configureServer(server) {
      server.middlewares.use((req, res, next) => {
        const match = /^\/(?:domains\/bhasa\/)?packs\/([a-z0-9_-]+)\/audio\/([a-z0-9_.-]+\.wav)$/.exec(
          req.url?.split("?")[0] ?? "",
        );
        if (!match?.[1] || !match[2]) return next();
        const packId = match[1];
        const fileName = match[2];
        const safeFile = basename(fileName);
        const filePath = resolve(packsRoot, packId, "audio", safeFile);
        if (!filePath.startsWith(resolve(packsRoot, packId, "audio")) || !existsSync(filePath)) {
          res.statusCode = 404;
          res.end();
          return;
        }
        res.setHeader("Content-Type", "audio/wav");
        res.end(readFileSync(filePath));
      });
    },
    writeBundle(options) {
      const outDir = options.dir ? resolve(options.dir) : fileURLToPath(new URL("dist", import.meta.url));
      for (const id of discoverStarterIds()) {
        const audioDir = resolve(packsRoot, id, "audio");
        if (!existsSync(audioDir)) continue;
        const targetDir = resolve(outDir, "packs", id, "audio");
        mkdirSync(targetDir, { recursive: true });
        for (const entry of readdirSync(audioDir)) {
          if (entry.endsWith(".wav")) {
            copyFileSync(resolve(audioDir, entry), resolve(targetDir, entry));
          }
        }
      }
    },
  };
}

// base "./": the same dist/ works at /, mounted at /domains/bhasa/, and inside a Tauri 2 shell.
export default defineConfig({
  base: "./",
  define: {
    __STARTERS__: JSON.stringify(discoverStarterIds().map(starter)),
    __BUNDLED_PACKS__: JSON.stringify(discoverStarterIds().map(bundledPack)),
    __BHASA_VERSION__: JSON.stringify(releaseVersion() || "0.0.0"),
  },
  plugins: [tailwindcss(), react(), bhasaAudioAssets()],
  build: { outDir: "dist", sourcemap: false, target: "es2022" },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["./src/test-setup.ts"],
    include: ["src/**/*.test.{ts,tsx}"],
  },
});
