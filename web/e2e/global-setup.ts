import { type ChildProcessByStdio, execFileSync, spawn } from "node:child_process";
import { existsSync } from "node:fs";
import path from "node:path";
import { createInterface } from "node:readline";
import type { Readable } from "node:stream";
import { type PreviewServer, preview } from "vite";
import { PYTHON, pythonEnv, SCRIPT, WEB } from "./fixture";

async function waitFor(child: ChildProcessByStdio<null, Readable, null>, seconds = 40) {
  let port: string | undefined;
  createInterface({ input: child.stdout }).on("line", (line) => {
    const match = /^bridge ready on http:\/\/127\.0\.0\.1:(\d+)$/.exec(line);
    if (match) port = match[1];
    console.log(line);
  });
  for (let i = 0; i < seconds * 4; i += 1) {
    if (child.exitCode !== null) throw new Error(`The e2e bridge exited (${child.exitCode})`);
    try {
      if (port && (await fetch(`http://127.0.0.1:${port}/.well-known/atma`)).ok) return port;
    } catch {
      // not up yet
    }
    await new Promise((r) => setTimeout(r, 250));
  }
  throw new Error(`The e2e bridge did not come up within ${seconds}s`);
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
    [SCRIPT, "serve", "--db", db, "--port", process.env.E2E_BRIDGE_PORT ?? "0", "--app-dir", dist],
    { env: pythonEnv(), stdio: ["ignore", "pipe", "inherit"] },
  );
  let server: PreviewServer | undefined;
  const cleanup = async () => {
    await server?.close();
    if (bridge.exitCode === null) {
      const exited = new Promise((resolve) => bridge.once("exit", resolve));
      bridge.kill("SIGTERM");
      await Promise.race([exited, new Promise((r) => setTimeout(r, 10000))]);
    }
    // The bridge drops its database as it stops; make sure of it either way.
    execFileSync(PYTHON, [SCRIPT, "drop", "--db", db], { env: pythonEnv(), stdio: "inherit" });
  };

  try {
    process.env.E2E_BRIDGE_PORT = await waitFor(bridge);
    server = await preview({
      root: WEB,
      preview: { host: "127.0.0.1", port: Number(process.env.E2E_PREVIEW_PORT ?? 0), strictPort: true },
    });
    const address = server.httpServer.address();
    if (!address || typeof address === "string") throw new Error("Missing E2E preview port");
    process.env.E2E_PREVIEW_PORT = String(address.port);
    console.log(`preview ready on http://127.0.0.1:${address.port}`);
    return cleanup;
  } catch (error) {
    await cleanup();
    throw error;
  }
}
