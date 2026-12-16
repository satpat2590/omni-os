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
        if (cmd === "play" && window.badTrack === args.id)
          throw Error("Invalid audio");
        if (cmd === "play")
          active = {
            id: args.id,
            paused: false,
            position: 24,
            bands: Array.from(
              { length: 32 },
              (_, i) => 0.35 + 0.32 * Math.cos(i * 0.65),
            ),
            trace: Array.from(
              { length: 256 },
              (_, i) => 0.4 * Math.sin(i * 0.13) + 0.2 * Math.cos(i * 0.74),
            ),
          };
        if (cmd === "control") active.paused = args.action === "pause";
        if (cmd === "status") return { ...active, ended: window.ended };
      },
    };
  });
  await p.goto("http://localhost:1420");
  p.setDefaultTimeout(5500);
  await p.getByTitle("Play", { exact: true }).click();
  await p.getByText("NOW PLAYING").waitFor();
  await p.waitForTimeout(500);
  await p.screenshot({ path: "/tmp/raga-listen.png" });
  for (const scene of [
    "Mycelium",
    "Nebula",
    "Oscilloscope",
    "Lotus",
    "Terminal",
    "Liquid Ink",
  ]) {
    await p.locator(".scene button").first().click();
    await p.getByRole("button", { name: scene, exact: true }).click();
    await p.getByRole("button", { name: /Palette/ }).click();
    await p.keyboard.press("Escape");
    const canvas = p.locator("canvas");
    await canvas.waitFor();
    await p.waitForTimeout(180);
    assert.match(await canvas.getAttribute("aria-label"), new RegExp(scene));
    if (scene !== "Liquid Ink")
      assert(
        await canvas.evaluate((c) =>
          c
            .getContext("2d")
            .getImageData(0, 0, c.width, c.height)
            .data.some((v, i) => i % 4 !== 3 && v > 55),
        ),
      );
    if (process.env.RAGA_SHOTS)
      await p.screenshot({ path: "/tmp/scene-" + scene + ".png" });
  }
  await p.emulateMedia({ reducedMotion: "reduce" });
  await p.waitForTimeout(250);
  const still = await p.locator("canvas").screenshot();
  await p.waitForTimeout(150);
  assert(still.equals(await p.locator("canvas").screenshot()));
  await p.keyboard.press("v");
  await p.waitForSelector(".page1");
  await p.keyboard.press("Escape");
  await p.getByPlaceholder("Find a track").fill("no results");
  await p.getByTitle("Next", { exact: true }).click();
  await p.locator("h1", { hasText: "Amber Current" }).waitFor();
  await p.getByPlaceholder("Find a track").fill("After");
  await p.getByTitle("Queue track").click();
  await p.evaluate(() => {
    window.badTrack = -3;
    window.ended = true;
  });
  await p.getByText("READY TO PLAY").waitFor();
  assert.equal(await p.locator(".queue .row").count(), 1);
  await p.evaluate(() => {
    window.badTrack = null;
    window.ended = false;
  });
  await p.locator(".error").click();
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
  await p.addInitScript(() => {
    const get = HTMLCanvasElement.prototype.getContext;
    HTMLCanvasElement.prototype.getContext = function (type, ...args) {
      return type === "webgl2" ? null : get.call(this, type, ...args);
    };
  });
  await p.reload();
  await p.locator(".stage>.art").waitFor();
  assert.deepEqual(errors, []);
  console.log("Listening room smoke passed");
} finally {
  await browser.close();
}
