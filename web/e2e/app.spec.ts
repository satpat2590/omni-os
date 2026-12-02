import { expect, type Page, test } from "@playwright/test";
import { invite, requireOwnerFor } from "./fixture";
import { BRIDGE_PORT, PREVIEW_PORT } from "./ports";

const unique = (browser: string, label: string) =>
  `${label} ${browser} ${Math.random().toString(36).slice(2, 7)}`;

/** The credential this browser stored, read back from IndexedDB, to prove where it isn't. */
async function storedCredential(page: Page): Promise<string> {
  return page.evaluate(
    () =>
      new Promise<string>((resolve, reject) => {
        const req = indexedDB.open("atma");
        req.onsuccess = () => {
          const get = req.result.transaction("kv").objectStore("kv").get("connection");
          get.onsuccess = () => resolve(get.result.credential);
          get.onerror = () => reject(get.error);
        };
        req.onerror = () => reject(req.error);
      }),
  );
}

async function pairHere(page: Page, url = "/app/", bridge?: string) {
  await page.goto(url);
  await expect(page.getByRole("heading", { name: "Connect to your Atma" })).toBeVisible();
  if (bridge) await page.getByLabel("Bridge address").fill(bridge);
  await page.getByLabel("Pairing code").fill(invite());
  await page.getByRole("button", { name: "Pair this device" }).click();
  await expect(page.getByRole("heading", { name: "Today" })).toBeVisible();
}

async function addTask(page: Page, title: string, kind = "task") {
  await page.getByRole("button", { name: "Add task" }).click();
  await page.getByLabel("Title").fill(title);
  await page.getByLabel("Kind").selectOption(kind);
  await page.getByRole("button", { name: "Add task" }).click();
  await expect(page.getByRole("status").filter({ hasText: `Added “${title}”` })).toBeVisible();
  await expect(page.getByText(title, { exact: true })).toBeVisible();
}

test("pair, add, complete and confirm", async ({ page, browserName }) => {
  const logs: string[] = [];
  page.on("console", (message) => logs.push(message.text()));
  await pairHere(page);
  // The bridge served the app, so it suggested itself.
  const title = unique(browserName, "Run 5k");
  await addTask(page, title);

  requireOwnerFor(title); // the app's own check-in now waits for the owner
  await page.getByRole("button", { name: `Complete ${title}` }).click();
  await page.getByLabel("Notes").fill("Easy pace, felt good");
  await page.getByRole("radio", { name: "4" }).check();
  await page.getByRole("button", { name: "Check in" }).click();
  await expect(page.getByRole("status").filter({ hasText: /Recorded \d+ points/ })).toBeVisible();
  await expect(page.getByText(title, { exact: true })).toHaveCount(0); // a one-off task leaves Today

  await page.getByRole("button", { name: "History" }).click();
  const row = page.getByRole("listitem").filter({ hasText: title });
  await expect(row.getByText("Needs you")).toBeVisible();
  await expect(row.getByText("Easy pace, felt good")).toBeVisible();
  await row.getByRole("button", { name: `Confirm ${title}` }).click();
  await expect(row.getByText("Self-verified")).toBeVisible();
  await expect(row.getByRole("button", { name: /Confirm/ })).toHaveCount(0);

  // The confirmation is the bridge's, not just the screen's.
  await page.reload();
  await page.getByRole("button", { name: "History" }).click();
  await expect(
    page.getByRole("listitem").filter({ hasText: title }).getByText("Self-verified"),
  ).toBeVisible();

  // The credential lives in IndexedDB only: not in the URL, web storage, cookies or the console.
  const credential = await storedCredential(page);
  expect(credential.length).toBeGreaterThan(20);
  expect(page.url()).not.toContain(credential);
  const webStorage = await page.evaluate(() => JSON.stringify({ ...localStorage, ...sessionStorage }));
  expect(webStorage).not.toContain(credential);
  expect(JSON.stringify(await page.context().cookies())).not.toContain(credential);
  expect(logs.join("\n")).not.toContain(credential);
});

test("an offline check-in is queued and replayed with the same request id", async ({
  page,
  context,
  browserName,
}) => {
  await pairHere(page);
  const title = unique(browserName, "Stretch");
  await addTask(page, title);

  const keys: string[] = [];
  page.on("request", (request) => {
    if (request.url().includes("/complete")) keys.push(request.headers()["idempotency-key"] ?? "");
  });
  const recorded = page.waitForResponse((r) => r.url().includes("/complete") && r.status() === 200);

  await context.setOffline(true);
  await page.getByRole("button", { name: `Complete ${title}` }).click();
  await page.getByRole("button", { name: "Check in" }).click();
  await expect(page.getByRole("status").filter({ hasText: "You're offline" }).first()).toBeVisible();
  await expect(
    page.getByTestId(/task-/).filter({ hasText: title }).getByText("Check-in waiting to send"),
  ).toBeVisible();

  await context.setOffline(false);
  await recorded;
  await expect(page.getByRole("status").filter({ hasText: "Sent 1 saved check-in." })).toBeVisible();
  const sent = keys.filter(Boolean);
  expect(sent.length).toBeGreaterThanOrEqual(1);
  expect(new Set(sent).size).toBe(1); // every attempt carried the one request id

  await page.getByRole("button", { name: "History" }).click();
  await expect(page.getByRole("listitem").filter({ hasText: title })).toHaveCount(1);
});

test("reads work offline from the saved copy", async ({ page, context, browserName }) => {
  await pairHere(page);
  const title = unique(browserName, "Read a chapter");
  await addTask(page, title);
  await page.reload(); // the saved copy now holds the new task, and the service worker the shell
  await expect(page.getByText(title, { exact: true })).toBeVisible();
  await page.evaluate(() => navigator.serviceWorker?.ready);

  await context.setOffline(true);
  await page.reload();
  await expect(page.getByText(title, { exact: true })).toBeVisible();
  await expect(page.getByRole("status").filter({ hasText: "You're offline." })).toBeVisible();
  await context.setOffline(false);
});

test("pairs from another origin through the CORS allowlist", async ({ page, browserName }) => {
  await pairHere(page, `http://127.0.0.1:${PREVIEW_PORT}/`, `http://127.0.0.1:${BRIDGE_PORT}`);
  await addTask(page, unique(browserName, "Water the plants"), "errand");
  await page.getByRole("button", { name: "Settings" }).click();
  await expect(page.getByText(`http://127.0.0.1:${BRIDGE_PORT}`)).toBeVisible();
});

test("a wrong pairing code is refused", async ({ page }) => {
  await page.goto("/app/");
  await page.getByLabel("Pairing code").fill("AAAAA-AAAAA");
  await page.getByRole("button", { name: "Pair this device" }).click();
  await expect(page.getByRole("alert")).toContainText("wrong, expired or already used");
});
