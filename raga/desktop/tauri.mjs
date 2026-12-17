// Keep CI packages in Tauri's standard output directory for artifact upload.
import { spawnSync } from "node:child_process";
import { createRequire } from "node:module";
import { dirname, join } from "node:path";

const cli = join(
  dirname(createRequire(import.meta.url).resolve("@tauri-apps/cli")),
  "tauri.js",
);
const args = process.argv.slice(2);
const localMac = process.platform === "darwin" && !process.env.CI;
const install =
  localMac &&
  args[0] === "build" &&
  !args.some((arg) => ["--no-bundle", "--help", "-h"].includes(arg));
const child = install
  ? spawnSync(
      "/usr/bin/python3",
      ["mac_update.py", process.execPath, cli, ...args.slice(1)],
      { stdio: "inherit" },
    )
  : spawnSync(process.execPath, [cli, ...args], { stdio: "inherit" });
if (child.error) throw child.error;
process.exitCode = child.status ?? 1;
