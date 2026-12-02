import { type ChildProcess, execFileSync, spawn } from "node:child_process";
import { existsSync } from "node:fs";
import path from "node:path";
import { PYTHON, pythonEnv, SCRIPT, WEB } from "./fixture";
import { BRIDGE_PORT, PREVIEW_PORT } from "./ports";

async function waitFor(url: string, child: ChildProcess, seconds = 40) {
  for (let i = 0; i < seconds * 4; i += 1) {
    if (child.exitCode !== null) throw new Error(`The e2e bridge exited (${child.exitCode})`);
    try {
      if ((await fetch(url)).ok) return;
    } catch {
      // not up yet
    }
    await new Promise((r) => setTimeout(r, 250));
  }
  throw new Error(`The e2e bridge did not come up at ${url}`);
}

export default async function globalSetup() {
  if (!process.env.ATMA_TEST_SERVER_URL) {
    throw new Error(
      "Set ATMA_TEST_SERVER_URL to a local Postgres server; the e2e bridge builds its own database there.",
    );
  }
  if (!existsSync(PYTHON)) throw new Error(`No Atma interpreter at ${PYTHON}: set ATMA_PYTHON`);
  const dist = path.join(WEB, "dist");
  if (!existsSync(path.join(dist, "index.html"))) throw new Error("Build the app first: npm run build");

  const db = `atma_e2e_${Date.now().toString(36)}${Math.random().toString(36).slice(2, 8)}`;
  process.env.E2E_DB = db; // workers inherit it
  const bridge = spawn(
    PYTHON,
    [
      SCRIPT,
      "serve",
      "--db",
      db,
      "--port",
      String(BRIDGE_PORT),
      "--app-dir",
      dist,
      "--origins",
      `http://127.0.0.1:${PREVIEW_PORT}`,
    ],
    { env: pythonEnv(), stdio: ["ignore", "inherit", "inherit"] },
  );
  await waitFor(`http://127.0.0.1:${BRIDGE_PORT}/.well-known/atma`, bridge);

  return async () => {
    if (bridge.exitCode === null) {
      const exited = new Promise((resolve) => bridge.once("exit", resolve));
      bridge.kill("SIGTERM");
      await Promise.race([exited, new Promise((r) => setTimeout(r, 10000))]);
    }
    // The bridge drops its database as it stops; make sure of it either way.
    execFileSync(PYTHON, [SCRIPT, "drop", "--db", db], { env: pythonEnv(), stdio: "inherit" });
  };
}
