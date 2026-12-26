// Talks to the throwaway bridge's database through e2e/bridge.py: pairing codes and task policies.
import { execFileSync } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
export const WEB = path.resolve(here, "..");
export const PYTHON = process.env.ATMA_PYTHON ?? path.resolve(WEB, "../atma/api/.venv/bin/python");
export const SCRIPT = path.join(here, "bridge.py");

export function pythonEnv(): NodeJS.ProcessEnv {
  // Only what the bridge needs, plus libpq's own PG* settings (a CI password): no inherited secrets
  // or service configuration.
  const libpq = Object.fromEntries(Object.entries(process.env).filter(([key]) => key.startsWith("PG")));
  return {
    ...libpq,
    PATH: process.env.PATH ?? "/usr/bin:/bin",
    HOME: process.env.HOME ?? "",
    PYTHON_DOTENV_DISABLED: "1",
    ATMA_TEST_SERVER_URL: process.env.ATMA_TEST_SERVER_URL ?? "",
  };
}

function db(): string {
  const name = process.env.E2E_DB;
  if (!name) throw new Error("E2E_DB is unset: run through playwright test (global setup)");
  return name;
}

function run(...args: string[]): string {
  return execFileSync(PYTHON, [SCRIPT, ...args, "--db", db()], { env: pythonEnv(), encoding: "utf8" }).trim();
}

/** A one-time pairing code for the app, with every permission the app uses. */
export const invite = (...allow: string[]) => run("invite", ...(allow.length ? ["--allow", ...allow] : []));
export const passkeyInvite = () => run("invite", "--passkey");

/** Give the task a policy under which the app's check-in waits for the owner (needs_owner). */
export const requireOwnerFor = (title: string) => run("policy", "--title", title);

/** Create or update a web login user on the throwaway bridge. */
export const createWebUser = (username: string, password: string, role: "owner" | "viewer" = "owner") =>
  run("user", "--username", username, "--password", password, "--role", role);
