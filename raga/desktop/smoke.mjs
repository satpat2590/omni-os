// Exercise the UI against a deterministic native command fixture.
import { chromium } from "playwright";
import assert from "node:assert/strict";
const browser = await chromium.launch({
  args: ["--enable-unsafe-swiftshader"],
});
try {
  const p = await browser.newPage({ viewport: { width: 1320, height: 830 } });
  const errors = [];
  p.on("pageerror", (e) => errors.push(e.message));
  p.on("console", (m) => {
    if (m.type() === "error") errors.push(m.text());
  });
  await p.addInitScript(() => {
    let active = null;
    const tracks = ["Glass Garden", "Amber Current", "After the Rain"].map(
      (title, i) => ({
        id: -1 - i,
        title,
        artist: "Raga",
        seconds: 126,
        album: "Room Studies",
        format: "WAV",
        rate: 44100,
        roots: [0],
      }),
    );
    window.__TAURI_INTERNALS__ = {
      transformCallback: () => 1,
      invoke: async (cmd, args) => {
        if (cmd === "library") return { tracks, folders: [] };
        if (cmd === "details")
          return [
            Array.from(
              { length: 360 },
              (_, i) =>
                0.15 + 0.64 * Math.abs(Math.sin(i * 0.72) * Math.cos(i / 9)),
            ),
            null,
          ];
        if (cmd === "play")
          active = {
            id: args.id,
            paused: false,
            position: 24,
            bands: Array(32).fill(0.4),
          };
        if (cmd === "control") active.paused = args.action === "pause";
        if (cmd === "status") return active;
      },
    };
  });
  await p.goto("http://localhost:1420");
  p.setDefaultTimeout(5500);
  await p.getByTitle("Play", { exact: true }).click();
  await p.getByText("NOW PLAYING").waitFor();
  await p.waitForTimeout(500);
  await p.screenshot({ path: "/tmp/raga-listen.png" });
  await p.keyboard.press("v");
  await p.waitForSelector(".page1");
  await p.keyboard.press("Escape");
  await p.getByPlaceholder("Find a track").fill("Amber");
  assert.equal(await p.locator(".rows .song").count(), 1);
  await p.locator(".rows .song").click();
  await p
    .locator("h1", { hasText: "Amber Current" })
    .waitFor()
    .catch(() => assert.fail("selection"));
  await p.getByRole("button", { name: "Studio", exact: true }).click();
  await p.getByTitle("Kick 2").click();
  assert.equal(await p.getByTitle("Kick 2").getAttribute("class"), "hit");
  await p.getByRole("button", { name: "Spotify", exact: true }).click();
  assert.equal(await p.locator("canvas").count(), 0);
  assert.deepEqual(errors, []);
  console.log("Listening room smoke passed");
} finally {
  await browser.close();
}
