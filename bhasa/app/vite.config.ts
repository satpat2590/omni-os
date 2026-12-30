import { readFileSync } from "node:fs";
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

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

// base "./": the same dist/ works at /, mounted at /domains/bhasa/, and inside a Tauri 2 shell.
export default defineConfig({
  base: "./",
  define: { __BHASA_VERSION__: JSON.stringify(releaseVersion() || "0.0.0") },
  plugins: [tailwindcss(), react()],
  build: { outDir: "dist", sourcemap: false, target: "es2022" },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["./src/test-setup.ts"],
    include: ["src/**/*.test.{ts,tsx}"],
  },
});
