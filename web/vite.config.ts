import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// base "./": the same build runs at the bridge's /app/, on any other origin, and inside a Tauri shell.
export default defineConfig({
  base: "./",
  plugins: [react()],
  build: { outDir: "dist", sourcemap: false, target: "es2022" },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["./src/test-setup.ts"],
    include: ["src/**/*.test.{ts,tsx}"],
  },
});
