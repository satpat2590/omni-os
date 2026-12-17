import { execFileSync } from "node:child_process";

if (process.platform === "darwin") {
  execFileSync("python3", ["-m", "unittest", "raga.tests.test_mac_update"], {
    cwd: new URL("../../", import.meta.url),
    stdio: "inherit",
  });
}
