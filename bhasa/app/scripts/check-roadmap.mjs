// With npm ci in web and bhasa/app, run against a local Bhasa Vite dev server.
import assert from "node:assert/strict";
import { createRequire } from "node:module";

const { chromium } = createRequire(new URL("../../../web/package.json", import.meta.url))("playwright");
const browser = await chromium.launch();
try {
  for (const [width, height] of [
    [1280, 800],
    [768, 1024],
    [390, 844],
  ]) {
    for (const language of ["ja", "hi"]) {
      const page = await browser.newPage({ viewport: { width, height } });
      await page.goto(`${process.argv[2] ?? "http://localhost:5173"}/#/languages/${language}`);
      const current = page.locator('.stone[aria-current="step"]');
      await current.waitFor();
      const capture = async (state) => {
        const gaps = await page.locator(".medal,.milestone > svg").evaluateAll((nodes) =>
          nodes.map((node) => {
            const icon = node.getBoundingClientRect();
            const label = node.nextElementSibling.getBoundingClientRect();
            return label.top - icon.bottom;
          }),
        );
        assert.ok(gaps.length > 1 && gaps.every((gap) => gap >= 4), `${language} ${width}: ${gaps}`);
        assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
        await page.screenshot({ path: `roadmap-${language}-${width}-${state}.png` });
      };
      await capture("start");
      // A disposable browser context with the first unit and one subsequent item learned.
      await page.evaluate(async (pack) => {
        const { bhasaKv } = await import("/src/lib/storage.ts");
        const { handleLocalBhasaRequest } = await import("/src/lib/localEngine.ts");
        const bundle = await handleLocalBhasaRequest("GET", `/api/bhasa/packs/${pack}`);
        const [first, second] = bundle.manifest.roadmap[0].units;
        const ids = [...first.item_ids, second.item_ids[0]];
        await bhasaKv.set("local:fsrs", {
          [pack]: Object.fromEntries(
            ids.map((id) => [`${id}::recall`, { state: "review", reps: 3, lapses: 0, stability: 9 }]),
          ),
        });
      }, language);
      await page.reload();
      await page.locator('[data-status="completed"]').first().waitFor();
      await capture("progress");
      await current.focus();
      await page.keyboard.press("Enter");
      const dialog = page.getByRole("dialog");
      await dialog.waitFor();
      await dialog.getByRole("link", { name: /Continue Unit/ }).waitFor();
      const box = await dialog.boundingBox();

      assert.ok(
        box && box.x >= 0 && box.x + box.width <= width && box.y >= 0 && box.y + box.height <= height,
      );
      await capture("preview");
      await page.keyboard.press("Escape");
      await dialog.waitFor({ state: "hidden" });
      assert.ok(await current.evaluate((el) => el === document.activeElement));
      console.log(language, width, "layout and keyboard passed");
      for (const stone of await page.locator(".stone").all()) {
        await stone.click();
        await dialog.waitFor();
        const rect = await dialog.boundingBox();
        assert.ok(
          rect &&
            rect.x >= 0 &&
            rect.x + rect.width <= width &&
            rect.y >= 0 &&
            rect.y + rect.height <= height,
        );
        await page.keyboard.press("Escape");
      }
      await page.close();
    }
  }
} finally {
  await browser.close();
}
