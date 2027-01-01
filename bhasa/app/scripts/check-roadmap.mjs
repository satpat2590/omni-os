// Run after npm ci in web and bhasa/app, with the Bhasa dev server running.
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
    const page = await browser.newPage({ viewport: { width, height } });
    for (const language of ["ja", "hi"]) {
      await page.goto(`${process.argv[2] ?? "http://localhost:5173"}/#/languages/${language}`);
      await page.reload();
      await page.locator(".bhasa-checkpoint-card").first().waitFor();
      const dots = page.locator(".bhasa-node-dot");
      const gaps = await dots.evaluateAll((nodes) =>
        nodes.map((node) => {
          const card = node.nextElementSibling.getBoundingClientRect();
          return card.left - node.getBoundingClientRect().right;
        }),
      );
      assert.ok(gaps.length > 1 && gaps.every((gap) => gap >= 4), `${language} ${width}: ${gaps}`);
      await page.screenshot({ path: `roadmap-${language}-${width}.png` });
      console.log(language, width, gaps.length, "nodes clear");
    }
    await page.close();
  }
} finally {
  await browser.close();
}
