// Run after npm run build with the same environment as npm run e2e.
import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import { test } from "node:test";
import { promisify } from "node:util";

test("two Chromium runs can pair through independent bridge and preview servers", async () => {
  const env = { ...process.env };
  delete env.E2E_BRIDGE_PORT;
  delete env.E2E_PREVIEW_PORT;
  const runs = await Promise.all(
    ["first", "second"].map((name) =>
      promisify(execFile)(
        process.execPath,
        [
          "node_modules/@playwright/test/cli.js",
          "test",
          "--project=chromium",
          "--grep=another origin",
          `--output=test-results/${name}`,
        ],
        { env },
      ),
    ),
  );
  const ports = runs.flatMap(({ stdout }) =>
    Array.from(stdout.matchAll(/(?:bridge|preview) ready on http:\/\/127\.0\.0\.1:(\d+)/g), (m) => m[1]),
  );
  assert.equal(new Set(ports).size, 4, `Expected four different ports, got ${ports}`);
});
