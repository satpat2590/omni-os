import { defineConfig, devices } from "@playwright/test";
import { BRIDGE_PORT, PREVIEW_PORT } from "./e2e/ports";

// End-to-end: the built app against a throwaway bridge and database (e2e/global-setup.ts), on all
// three engines. The bridge serves the app at /app/; `vite preview` serves the same build on a second
// origin to exercise CORS (the bridge allows loopback origins). Run `npm run build` first.
export default defineConfig({
  testDir: "e2e",
  globalSetup: "./e2e/global-setup.ts",
  timeout: 30000,
  expect: { timeout: 10000 },
  // One retry in CI absorbs an intermittent engine hiccup; a retry is reported as flaky, not hidden.
  retries: process.env.CI ? 1 : 0,
  workers: 3,
  reporter: [["list"]],
  use: {
    baseURL: `http://127.0.0.1:${BRIDGE_PORT}`,
    trace: "retain-on-failure",
  },
  webServer: {
    command: `npx vite preview --host 127.0.0.1 --port ${PREVIEW_PORT} --strictPort`,
    url: `http://127.0.0.1:${PREVIEW_PORT}/`,
    reuseExistingServer: false,
    stdout: "ignore",
  },
  projects: [
    { name: "chromium", use: { ...devices["Desktop Chrome"] } },
    { name: "firefox", use: { ...devices["Desktop Firefox"] } },
    { name: "webkit", use: { ...devices["Desktop Safari"] } },
  ],
});
