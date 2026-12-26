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
        if (cmd === "producer_project") {
          if (args.data === null) return window.project;
          window.project = args.data;
          return "Project saved";
        }
        if (cmd === "ensemble_save") {
          window.bounce = {
            size: args.byteLength,
            nonzero: args.some((x) => x !== 0),
          };
          return "Saved as WAV";
        }
        if (cmd === "remote") {
          if (args.action === "health")
            return {
              origin: "https://music.example",
              changes: { projects: 1, library: 1 },
            };
          if (args.action === "library")
            return {
              tracks: [
                { name: "Remote demo", size: 800, id: "fixture", roots: [] },
              ],
              folders: [],
            };
          if (args.action === "projects") return [];
          if (args.action === "save") throw Error("Revision conflict");
        }
        if (cmd === "listen_voice") {
          args.meter.onmessage([57, 0.62]);
          return new Promise((resolve) => {
            window.finish = () => resolve(Array(25).fill(57));
          });
        }
        if (cmd === "stop_voice") window.finish?.();
        if (cmd === "studio_default")
          return {
            name: "Glass Garden",
            bpm: 122,
            swing: 0.1,
            seed: 42,
            pads: Array.from({ length: 16 }, (_, i) => ({
              voice: i < 6 ? { Sample: i } : "Sine",
              trim: [0, 1],
              gain: 1,
              pan: 0,
              attack: 0.01,
              release: 0.5,
              stretch: 1,
              cutoff: 12000,
              drive: 0,
              delay: 0.2,
              reverb: 0.1,
              normalize: false,
              reverse: false,
            })),
            patterns: [{ steps: 16, hits: [] }],
            arrangement: [0],
          };
        if (cmd === "waveform")
          return Array.from({ length: 256 }, (_, i) =>
            Math.abs(Math.sin(i * 1.31) * Math.cos(i / 14)),
          );
        if (cmd === "studio_ticket") return 1;
        if (cmd === "studio") {
          window.lastRender = args;
          return args.ticket === null ? "WAV saved" : "";
        }
        if (cmd === "reset_stage") return 1;
        if (cmd === "chime") window.note = args.note;

        if (cmd === "mix")
          return [
            [0, !!window.deckRunning],
            [0, false],
          ];
        if (cmd === "deck" && args.action === "play") window.deckRunning = true;
        if (cmd === "crate_export") {
          window.crate = args.ids;
          return true;
        }
        if (cmd === "live") window.code = args.code;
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
  const button = (name) => p.getByRole("button", { name, exact: true });
  await button("Play pattern").waitFor();
  await p.setViewportSize({ width: 860, height: 600 });
  await button("Voice to notes").click();
  await button("Start microphone").click();
  await p.locator(".takeView b").getByText("A3").waitFor();
  await button("Finish take").click();
  await p
    .getByLabel("Voice instrument")
    .selectOption({ label: "Electric piano" });
  await button("Preview").click();
  await button("Stop").click();
  await button("Add to A").click();
  assert.equal(await button("A3 step 1").getAttribute("aria-pressed"), "true");
  await button("Electric piano").waitFor();
  await button("Save project as…").click();
  await p.getByText("Project saved").waitFor();
  await p.screenshot({ path: "/tmp/omni-316-small.png" });
  await button("Blank").click();
  await button("Open project").click();
  await button("Electric piano").waitFor();
  await button("Pattern A").click();
  assert.equal(await button("A3 step 1").getAttribute("aria-pressed"), "true");
  await button("Undo").click();
  await button("Undo").click();
  await button("Undo").click();
  assert.equal(await p.locator(".prStep[aria-pressed=true]").count(), 0);
  await button("Grand piano").waitFor();
  await button("Add pattern").click();
  await button("Pattern E").waitFor();
  await button("Undo").click();
  await p.setViewportSize({ width: 1320, height: 830 });
  await button("Starter").click();
  await p.screenshot({ path: "/tmp/omni-316-producer.png" });
  await button("Ensemble").click();
  await button("Play loop").waitFor();
  await button("Play loop").hover();
  await p.mouse.move(2, 2);
  await p.screenshot({ path: "/tmp/ensemble.png" });
  await button("Play loop").click();
  await p.locator(".enBeats .now").waitFor();
  await button("Stop").click();
  await button("Clear").click();
  assert.ok(await button("Save WAV").isDisabled());
  // Start with focus on Clear: Space must run the transport, not clear again.
  const key = (k) => p.keyboard.press(k);
  await key("Space");
  await button("Stop").waitFor();
  await key("Space");
  await key("Shift+a");
  await key("Shift+g");
  await button("Harp step 1 D3").waitFor();
  await button("Harp step 2 A3").waitFor();
  await key("ArrowDown");
  assert.equal(
    await p.locator(":focus").getAttribute("aria-label"),
    "Tin whistle step 3",
  );
  await key("Enter");
  await button("Tin whistle step 3 D5").waitFor();
  await key("m");
  await button("Unmute Tin whistle").waitFor();
  await key("=");
  assert.equal(await p.getByLabel("Tempo").inputValue(), "117");
  await key("-");
  await key("Shift+Slash");
  await p.getByText("Write and advance").waitFor();
  await key("r");
  assert.ok(await button("Record").isVisible());
  await key("Escape");
  await key("ArrowUp");
  await key("r");
  await key("v");
  await key("j");
  await key("r");
  await key("Space");
  assert.equal(await p.locator(".enRow.chosen .enName").textContent(), "Harp");
  assert.equal(
    await p
      .locator(".enRow")
      .filter({ has: button("Shaker") })
      .locator(".enCell[aria-pressed=true]")
      .count(),
    1,
  );
  await key("Control+s");
  await p.getByText("Saved as WAV").waitFor();
  await key("Control+z");
  assert.equal(
    await p
      .locator(".enRow")
      .filter({ has: button("Shaker") })
      .locator(".enCell[aria-pressed=true]")
      .count(),
    0,
  );
  await button("Clear").click();
  await button("Harp F4").click();
  await button("Harp step 1").click();
  await button("Harp step 1 F4").waitFor();
  await button("Mute Harp").click();
  assert.ok(await button("Save WAV").isDisabled());
  await button("Undo").click();
  await button("Tin whistle").click();
  await button("Record").click();
  await p.keyboard.press("g");
  await p.locator(".enRow.chosen .enCell[aria-pressed=true]").waitFor();
  await p.keyboard.press("j");
  await button("Finish take").click();
  await button("Stop").click();
  await button("Save WAV").click();
  await p.getByText("Saved as WAV").waitFor();
  assert.deepEqual(await p.evaluate(() => window.bounce), {
    size: 4 * Math.round((44100 * 480) / 116),
    nonzero: true,
  });
  await button("Undo").click();
  assert.equal(
    await p.locator(".enRow.chosen .enCell[aria-pressed=true]").count(),
    0,
  );
  await button("Starter").click();
  await button("Undo").click();
  await button("Listen").click();
  await button("Ensemble").click();
  await button("Harp step 1 F4").waitFor();
  await key("p");
  await button("Play pattern").waitFor();
  await key("o");
  await key("Control+s");
  await p.getByText("Saved as WAV").waitFor();
  const bounce = await p.evaluate(() => window.bounce);
  assert.ok(bounce.nonzero);
  assert.ok(bounce.size > 4 * Math.round((44100 * 4 * 240) / 112)); // release after the last bar
  await button("Play song").click();
  await p.locator(".clip[aria-pressed=true]").waitFor();
  assert.ok(await button("Record").isDisabled());
  await key("Space");
  await button("Pattern A").click();
  await button("Clear A").click();
  await key("Shift+a");
  await key("ArrowLeft");
  await key("Shift+ArrowRight");
  assert.equal(await p.locator(".prStep.tail").count(), 2);
  await button("Clear A").click();
  await key("r");
  await p.keyboard.down("a");
  await p.keyboard.down("f");
  await p.keyboard.down("g");
  await key("z");
  await p.waitForTimeout(300);
  for (const k of ["a", "f", "g"]) await p.keyboard.up(k);
  await key("r");
  await key("Space");
  assert.equal(await p.locator(".prStep[aria-pressed=true]").count(), 3);
  assert.ok((await p.locator(".prStep.tail").count()) >= 3);
  await button("Drum kit").click();
  assert.equal(await p.locator(".prStep[aria-pressed=true]").count(), 1);
  await button("Switch drum sound").click();
  await button("Copy to B").click();
  await button("Snare step 5").click();
  await key("Shift+Comma");
  await button("Pedal hat step 5").waitFor();
  assert.equal(
    await button("Pedal hat step 5").getAttribute("aria-pressed"),
    "true",
  );
  await key("q");
  await p.waitForFunction(
    () => document.activeElement?.getAttribute("aria-label") === "G4 step 6",
  );
  await key("ArrowUp");
  await key("ArrowUp");
  for (let i = 0; i < 4; i++) await key("q");
  await p.waitForFunction(
    () =>
      document.activeElement?.getAttribute("aria-label") === "Pedal hat step 6",
  );
  await button("Pattern A").click();
  assert.equal(
    await button("Snare step 5").getAttribute("aria-pressed"),
    "false",
  );
  await key("q");
  await button("Grand piano").waitFor();
  await key("p");
  await button("Harp step 1 F4").waitFor();
  await key("p");
  assert.equal(await p.locator(".prStep[aria-pressed=true]").count(), 3);
  await key("p");
  await button("Listen").click();
  await p.getByTitle("Play", { exact: true }).click();
  await p.getByText("NOW PLAYING").waitFor();
  await p.waitForTimeout(500);
  await p.screenshot({ path: "/tmp/raga-listen.png" });
  for (const scene of [
    "Still Garden",
    "Pulse Lattice",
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
  // A shared chord tone should remain one hit, with its original velocity.
  const session = () =>
    p.evaluate(() => JSON.parse(localStorage.getItem("raga.studio.v1")));
  const patternNumber = p.getByLabel("Pattern", { exact: true });
  await button("Duplicate").click();
  await button("Piano roll").click();
  await p.getByTitle("E4 1", { exact: true }).click();
  await p.getByLabel("velocity", { exact: true }).press("End");
  await p.getByLabel("Chord").selectOption("Major");
  await p.getByTitle("C4 1", { exact: true }).click();
  const hits = (await session()).project.patterns[1].hits;
  assert.deepEqual(
    hits.map((h) => h.note),
    [64, 60, 67],
  );
  assert.equal(hits[0].velocity, 1);
  await p.getByLabel("Track", { exact: true }).selectOption("1");
  assert.equal(await p.getByLabel("MIDI", { exact: true }).count(), 0);
  await p.getByLabel("velocity", { exact: true }).press("Home");
  assert.deepEqual((await session()).project.patterns[1].hits, hits);
  await p.getByTitle("Undo", { exact: true }).click();
  assert.equal(await patternNumber.inputValue(), "1");
  assert.equal((await session()).project.patterns[1].hits.length, 1);
  await p.getByTitle("Redo", { exact: true }).click();
  assert.equal(await patternNumber.inputValue(), "1");
  assert.deepEqual((await session()).project.patterns[1].hits, hits);
  await p.getByLabel("Track", { exact: true }).selectOption("0");
  await p.getByTitle("C4 1", { exact: true }).click({ button: "right" });
  await p.getByLabel("MIDI", { exact: true }).waitFor();
  await button("Lab").click();
  await p.getByLabel("Source", { exact: true }).waitFor();
  await button("Studio").click();
  await p.getByText("NEW NOTES", { exact: true }).waitFor();
  await button("Save snapshot").click();
  await button("Original").click();
  await button("Replace").click();
  await button("Load").click();
  await button("Replace").click();
  assert.deepEqual((await session()).project.patterns[1].hits, hits);
  await p.evaluate(() => localStorage.setItem("raga.studio.v1.saved", "{"));
  await button("Load").click();
  await button("Replace").click();
  await p.getByText(/Could not read the snapshot/).waitFor();
  assert.deepEqual((await session()).project.patterns[1].hits, hits);
  await button("Original").click();
  await button("Replace").click();
  await button("Listen").click();
  await button("Studio").click();
  await p.getByTitle("Kick 2").click();
  assert.equal(await p.getByTitle("Kick 2").getAttribute("class"), "hit");
  await p.getByTitle("Undo").click();
  assert.equal(
    await p.getByTitle("Kick 2").getAttribute("aria-pressed"),
    "false",
  );
  await p.getByTitle("Redo").click();
  await p.getByText("Duplicate", { exact: true }).click();
  await p.getByText("+ Append").click();
  await p.getByText("Piano roll", { exact: true }).click();
  await p.getByLabel("Chord").selectOption("Minor");
  await p.getByTitle("C4 5", { exact: true }).click();
  await p.getByText("Pattern", { exact: true }).click();
  await p.waitForFunction(() => window.lastRender?.ticket === 1);
  assert.deepEqual(
    await p.evaluate(() => window.lastRender.project.arrangement),
    [1],
  );
  await p.getByText("Original", { exact: true }).click();
  await p.getByText("Cancel", { exact: true }).click();
  await p.getByText("WAV", { exact: true }).click();
  await p.getByText("WAV saved").waitFor();
  assert.deepEqual(
    await p.evaluate(() => window.lastRender.project.arrangement),
    [0, 1],
  );
  assert.equal(
    await p.evaluate(() => window.lastRender.project.patterns[1].hits.length),
    4,
  );
  await p.getByText("Drums", { exact: true }).click();
  await p.screenshot({ path: "/tmp/raga-studio.png" });
  await p.getByRole("button", { name: "Lab", exact: true }).click();
  await p.getByLabel("Source").selectOption("t-2");
  await p.getByText("reverse", { exact: true }).click();
  await p.getByText("Audition", { exact: true }).click();
  await p.waitForFunction(() => window.lastRender.tracks[0] === -2);
  assert.equal(
    await p.evaluate(() => window.lastRender.project.pads[0].reverse),
    true,
  );
  await p.locator(".scope i").first().waitFor();
  await p.screenshot({ path: "/tmp/raga-lab.png" });
  await p.getByRole("button", { name: "Perform", exact: true }).click();
  await p.getByText("Play A", { exact: true }).click();
  await p.getByText("Pause A", { exact: true }).waitFor();
  await p.getByText("+ Crate").first().click();
  await p.getByText("Export M3U8").click();
  assert.deepEqual(await p.evaluate(() => window.crate), [-1]);
  await p.getByText("Run loop").click();
  await p.getByText("Apply", { exact: true }).waitFor();
  assert.match(await p.evaluate(() => window.code), /kick/);
  await p.screenshot({ path: "/tmp/raga-perform.png" });
  await p.getByText("Stop loop").click();
  await p.getByText("Live Studio", { exact: true }).click();
  await p.locator(".notes button").first().click();
  await p.waitForFunction(() => window.note === 0);
  await p.keyboard.press("k");
  await p.waitForFunction(() => window.note === 6);
  await p.screenshot({ path: "/tmp/raga-bloom.png" });
  await p.getByLabel("Live pattern").fill("glass");
  await p.keyboard.press("a");
  assert.equal(await p.evaluate(() => window.note), 6);
  await p.getByText("Raga Native", { exact: true }).click();
  assert.equal(await p.getByLabel("Live pattern").inputValue(), "glassa");
  assert.ok(await p.getByText("Export M3U8").isEnabled());
  assert.equal(
    await p.getByText(/Spotify|djay|VirtualDJ|rekordbox/i).count(),
    0,
  );
  await button("Omni").click();
  await button("Use this computer").click();
  assert.equal(
    await p.getByLabel("Host origin").inputValue(),
    "http://127.0.0.1:8614",
  );
  await button("Another computer").click();
  assert.equal(await p.getByLabel("Host origin").inputValue(), "");
  await p.getByText("Reconnect saved device").click();
  await p.getByText(/Remote demo/).waitFor();
  await p.getByPlaceholder("Title").fill("Glass session");
  await p.getByText("Save revision").click();
  await p.getByText(/Revision conflict/).waitFor();
  assert.equal(await p.getByPlaceholder("Title").inputValue(), "Glass session");
  await p.getByText("Discard draft").click();
  await p.getByText("Disconnect", { exact: true }).click();
  await p.getByText("Pair a device").waitFor();
  await p.addInitScript(() => {
    const get = HTMLCanvasElement.prototype.getContext;
    HTMLCanvasElement.prototype.getContext = function (type, ...args) {
      return type === "webgl2" ? null : get.call(this, type, ...args);
    };
  });
  await p.reload();
  await button("Listen").click();
  await p.locator(".stage>.art").waitFor();
  // A broken draft must leave navigation and the recoverable original data intact.
  await p.evaluate(() => {
    localStorage.setItem("volume", "{");
    localStorage.setItem("favorites", "{}");
    localStorage.setItem("raga.studio.v1", '{"project":{}}');
  });
  await p.reload();
  await button("Listen").click();
  await p.getByTitle("Favorite", { exact: true }).click();
  await button("Studio").click();
  await p.getByText(/Could not read the Studio draft/).waitFor();
  assert.deepEqual(await session(), { project: {} });
  await p.getByTitle("Kick 2").click();
  assert.equal((await session()).project.patterns[0].hits.length, 1);
  await p.getByTitle("Undo", { exact: true }).click();
  assert.equal((await session()).project.patterns[0].hits.length, 0);
  assert.deepEqual(errors, []);
  console.log("Listening room smoke passed");
} finally {
  await browser.close();
}
