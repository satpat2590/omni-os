import { expect, type Page, test } from "@playwright/test";
import { createWebUser, invite, passkeyInvite, requireOwnerFor } from "./fixture";

// Workers inherit the actual listening ports from global setup.
const { E2E_BRIDGE_PORT: BRIDGE_PORT, E2E_PREVIEW_PORT: PREVIEW_PORT } = process.env;
test.use({ baseURL: `http://127.0.0.1:${BRIDGE_PORT}` });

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

async function openPairMode(page: Page) {
  await expect(page.locator("main")).toHaveAttribute("data-auth-ready", "true");
  const pairToggle = page.getByRole("button", { name: /Pair with a one-time code/i });
  if (await pairToggle.isVisible().catch(() => false)) {
    await pairToggle.click();
  }
}

async function pairHere(page: Page, url = "/app/", bridge?: string) {
  await page.goto(url);
  await openPairMode(page);
  await expect(page.getByRole("heading", { name: "Connect to your Atma" })).toBeVisible();
  if (bridge) await page.getByLabel("Bridge address").fill(bridge);
  await page.getByLabel("Pairing code").fill(invite());
  await page.getByRole("button", { name: "Pair this device" }).click();
  // Default landing is Soul Tree Sanctuary; switch to Dharma (Today) for task tests.
  await expect(page.getByRole("region", { name: "Soul Tree" })).toBeVisible();
  await goToDharma(page);
}

async function goToDharma(page: Page) {
  await page.getByRole("navigation", { name: "Main" }).getByRole("button", { name: "Dharma" }).click();
  await expect(page.getByRole("heading", { name: "Today" })).toBeVisible();
}

async function goToHistory(page: Page) {
  await page.getByRole("navigation", { name: "Main" }).getByRole("button", { name: "History" }).click();
  await expect(page.getByRole("heading", { name: "History" })).toBeVisible();
}

async function goToSettings(page: Page) {
  await page.getByRole("navigation", { name: "Main" }).getByRole("button", { name: "Settings" }).click();
  await expect(page.getByRole("heading", { name: "Settings" })).toBeVisible();
}

async function addTask(page: Page, title: string, kind = "task") {
  await page.getByRole("button", { name: "Add task" }).first().click();
  await page.getByLabel("Title").fill(title);
  await page.getByLabel("Kind").selectOption(kind);
  await page.getByRole("button", { name: "Add task" }).click();
  await expect(page.getByRole("status").filter({ hasText: `Added “${title}”` })).toBeVisible();
  await expect(page.getByText(title, { exact: true })).toBeVisible();
}

test("enroll a device-bound passkey and return after signing out", async ({
  page,
  browserName,
  context,
  request,
}) => {
  test.skip(browserName !== "chromium", "The virtual authenticator uses Chromium DevTools.");
  const origin = `http://localhost:${BRIDGE_PORT}`;
  const authenticator = await context.newCDPSession(page);
  await authenticator.send("WebAuthn.enable");
  await authenticator.send("WebAuthn.addVirtualAuthenticator", {
    options: {
      protocol: "ctap2",
      transport: "usb",
      hasResidentKey: true,
      hasUserVerification: true,
      isUserVerified: true,
      automaticPresenceSimulation: true,
    },
  });
  const code = passkeyInvite();
  expect((await request.post(`${origin}/api/pair`, { data: { code } })).status()).toBe(400);
  await page.goto(`${origin}/app/`);
  await expect(page.locator("main")).toHaveAttribute("data-auth-ready", "true");
  await page.getByLabel("Passkey invite").fill(code);
  await page.getByRole("button", { name: "Enroll a passkey" }).click();
  await expect(page.getByRole("region", { name: "Soul Tree" })).toBeVisible();
  await goToDharma(page);
  await addTask(page, unique(browserName, "Passkey check"));
  expect(await storedCredential(page)).toBe("");
  const cookie = (await context.cookies()).find((item) => item.name === "__Host-atma-session");
  expect(cookie).toMatchObject({ httpOnly: true, secure: true, sameSite: "Strict" });
  await page.reload();
  await expect(page.getByRole("region", { name: "Soul Tree" })).toBeVisible();
  await goToSettings(page);
  await page.getByRole("button", { name: "Sign out" }).click();
  await page.getByRole("button", { name: "Yes, sign out" }).click();
  await expect(page.getByRole("button", { name: "Sign in with a passkey" })).toBeVisible();
  expect((await context.cookies()).some((item) => item.name === "__Host-atma-session")).toBe(false);
  await page.getByRole("button", { name: "Sign in with a passkey" }).click();
  await expect(page.getByRole("region", { name: "Soul Tree" })).toBeVisible();
});

test("pair, add, complete and confirm", async ({ page, browserName }) => {
  const logs: string[] = [];
  page.on("console", (message) => logs.push(message.text()));
  await pairHere(page);
  const title = unique(browserName, "Run 5k");
  await addTask(page, title);

  requireOwnerFor(title); // the app's own check-in now waits for the owner
  await page.getByRole("button", { name: `Complete ${title}` }).click();
  await page.getByLabel("Notes").fill("Easy pace, felt good");
  await page.getByRole("radio", { name: "4" }).check();
  await page.getByRole("button", { name: "Check in" }).click();
  await expect(page.getByRole("status").filter({ hasText: /Recorded \d+ points/ })).toBeVisible();
  await expect(page.getByText(title, { exact: true })).toHaveCount(0); // a one-off task leaves Today

  await goToHistory(page);
  const row = page.getByRole("listitem").filter({ hasText: title });
  await expect(row.getByText("Needs you")).toBeVisible();
  await expect(row.getByText("Easy pace, felt good")).toBeVisible();
  await row.getByRole("button", { name: `Confirm ${title}` }).click();
  await expect(row.getByText("Self-verified")).toBeVisible();
  await expect(row.getByRole("button", { name: /Confirm/ })).toHaveCount(0);

  // The confirmation is the bridge's, not just the screen's.
  await page.reload();
  await goToHistory(page);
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

  await goToHistory(page);
  await expect(page.getByRole("listitem").filter({ hasText: title })).toHaveCount(1);
});

test("a check-in queued offline lands on its original routine day", async ({
  page,
  context,
  browserName,
}) => {
  await pairHere(page);
  const title = unique(browserName, "Practice");
  await page.getByRole("button", { name: "Add task" }).first().click();
  await page.getByLabel("Title").fill(title);
  await page.getByLabel("Kind").selectOption("routine");
  await page.getByLabel("Times per week").fill("7");
  await page.getByRole("button", { name: "Add task" }).click();
  await expect(page.getByRole("status").filter({ hasText: `Added “${title}”` })).toBeVisible();

  // The success message precedes the task refresh. Wait for the cached routine before going offline.
  const complete = page.getByRole("button", { name: `Complete ${title}` });
  await expect(complete).toBeVisible();

  // Queue on Saturday, then replay on Monday across the week boundary.
  await page.clock.setFixedTime(new Date("2026-12-05T15:00:00Z"));
  await context.setOffline(true);
  await complete.click();
  await page.getByLabel("Notes").fill("Saturday practice");
  await page.getByRole("button", { name: "Check in" }).click();
  await expect(page.getByRole("status").filter({ hasText: "You're offline" }).first()).toBeVisible();
  await expect(
    page.getByTestId(/task-/).filter({ hasText: title }).getByText("Check-in waiting to send"),
  ).toBeVisible();

  await page.clock.setFixedTime(new Date("2026-12-07T15:00:00Z"));
  const recorded = page.waitForResponse((r) => r.url().includes("/complete") && r.status() === 200);
  await context.setOffline(false);
  await recorded;
  await expect(page.getByRole("status").filter({ hasText: "Sent 1 saved check-in." })).toBeVisible();

  // The completion is dated Saturday, not the Monday it was replayed.
  const credential = await storedCredential(page);
  const completions = await page.evaluate(async (cred: string) => {
    const res = await fetch("/api/completions?limit=50", {
      headers: { Authorization: `Bearer ${cred}` },
    });
    return (await res.json()) as { task_title: string; completed_at: string; notes: string }[];
  }, credential);
  const done = completions.find((c) => c.task_title === title);
  expect(done?.completed_at.startsWith("2026-12-05")).toBe(true);
  expect(done?.notes).toBe("Saturday practice");

  await goToHistory(page);
  const row = page.getByRole("listitem").filter({ hasText: title });
  await expect(row).toHaveCount(1);
  await expect(row.getByText("Saturday practice")).toBeVisible();

  // The routine's current week is untouched, so the check-in did not land on the replay day.
  await goToDharma(page);
  await expect(
    page.getByTestId(/task-/).filter({ hasText: title }).getByText("0 of 7 this period"),
  ).toBeVisible();
});

test("reads work offline from the saved copy", async ({ page, context, browserName }) => {
  await pairHere(page);
  const title = unique(browserName, "Read a chapter");
  await addTask(page, title);
  await page.reload(); // the saved copy now holds the new task, and the service worker the shell
  await goToDharma(page);
  await expect(page.getByText(title, { exact: true })).toBeVisible();
  await page.evaluate(() => navigator.serviceWorker?.ready);

  await context.setOffline(true);
  await page.reload();
  await goToDharma(page);
  await expect(page.getByText(title, { exact: true })).toBeVisible();
  await expect(page.getByRole("status").filter({ hasText: "You're offline." })).toBeVisible();
  await context.setOffline(false);
});

test("pairs from another origin through the CORS allowlist", async ({ page, browserName }) => {
  await pairHere(page, `http://127.0.0.1:${PREVIEW_PORT}/`, `http://127.0.0.1:${BRIDGE_PORT}`);
  await addTask(page, unique(browserName, "Water the plants"), "errand");
  await goToSettings(page);
  await expect(page.getByText(`http://127.0.0.1:${BRIDGE_PORT}`)).toBeVisible();
});

test("a wrong pairing code is refused", async ({ page }) => {
  await page.goto("/app/");
  await openPairMode(page);
  await page.getByLabel("Pairing code").fill("AAAAA-AAAAA");
  await page.getByRole("button", { name: "Pair this device" }).click();
  await expect(page.getByRole("alert")).toContainText("wrong, expired or already used");
});

test("web sign-in lands on Soul Tree Sanctuary, inspects a domain, and signs out cleanly", async ({
  page,
  browserName,
}) => {
  const ownerUser = `owner_${browserName}_${Math.random().toString(36).slice(2, 6)}`;
  const viewerUser = `viewer_${browserName}_${Math.random().toString(36).slice(2, 6)}`;
  createWebUser(ownerUser, "secret-passphrase-1", "owner");
  createWebUser(viewerUser, "viewer-passphrase-1", "viewer");

  await page.goto("/app/");
  await expect(page.locator("main")).toHaveAttribute("data-auth-ready", "true");
  const passwordToggle = page.getByRole("button", { name: /Sign in with password instead/i });
  if (await passwordToggle.isVisible().catch(() => false)) await passwordToggle.click();
  await expect(page.getByLabel("Username or email")).toBeVisible();
  await page.getByLabel("Username or email").fill(ownerUser);
  await page.getByLabel("Password").fill("secret-passphrase-1");
  await page.getByRole("button", { name: "Sign in" }).click();

  await expect(page.getByRole("region", { name: "Soul Tree" })).toBeVisible();
  await page.getByRole("button", { name: "List" }).click();
  const canopyList = page.getByRole("list", { name: "Soul Tree canopy list" });
  await expect(canopyList).toBeVisible();
  await expect(canopyList.getByText("Errand")).toHaveCount(0);
  await canopyList.getByRole("button").first().click();
  await expect(page.getByRole("button", { name: "Close inspector" })).toBeVisible();

  await goToSettings(page);
  await expect(page.getByText("Connected Guides & Devices")).toBeVisible();
  await page.getByRole("button", { name: "Sign out" }).click();
  await page.getByRole("button", { name: "Yes, sign out" }).click();
  await expect(page.locator("main")).toHaveAttribute("data-auth-ready", "true");
  const passwordAgain = page.getByRole("button", { name: /Sign in with password instead/i });
  if (await passwordAgain.isVisible().catch(() => false)) await passwordAgain.click();
  await expect(page.getByLabel("Username or email")).toBeVisible();

  // Sign in as read-only viewer: can view Soul Tree, cannot add tasks.
  await page.getByLabel("Username or email").fill(viewerUser);
  await page.getByLabel("Password").fill("viewer-passphrase-1");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("region", { name: "Soul Tree" })).toBeVisible();
  await goToDharma(page);
  await expect(page.getByRole("button", { name: "Add task" })).toHaveCount(0);
});

test("omni studio domain rail, command palette, theme toggle, and zero external font requests", async ({
  page,
}) => {
  const externalFonts: string[] = [];
  page.on("request", (req) => {
    if (req.url().includes("fonts.googleapis.com") || req.url().includes("fonts.gstatic.com")) {
      externalFonts.push(req.url());
    }
  });

  await pairHere(page);
  expect(externalFonts).toHaveLength(0);

  // Navigate via Left Omni Domain Rail through live /api/host/* workspaces
  const rail = page.getByRole("navigation", { name: "Main" });
  await rail.getByRole("button", { name: "Host Overview" }).click();
  await expect(page.getByRole("heading", { name: "Host Overview" })).toBeVisible();
  await expect(page.getByText("Database healthy")).toBeVisible();
  await expect(page.getByText("built-in")).toBeVisible();

  await rail.getByRole("button", { name: "Jobs & Ledger" }).click();
  await expect(page.getByRole("heading", { name: "Jobs & Ledger" })).toBeVisible();

  await rail.getByRole("button", { name: "Odin" }).click();
  await expect(page.getByRole("heading", { name: "Odin" })).toBeVisible();

  await rail.getByRole("button", { name: "Plugins" }).click();
  await expect(page.getByRole("heading", { name: "Plugins", exact: true })).toBeVisible();

  // Open Command Palette and jump back to Soul Tree
  await page.getByRole("button", { name: "Open command palette" }).click();
  const dialog = page.getByRole("dialog", { name: "Command palette" });
  await expect(dialog).toBeVisible();
  await dialog.getByRole("searchbox", { name: "Search commands" }).fill("Soul Tree");
  await dialog.getByRole("option", { name: /Soul Tree/ }).click();
  await expect(page.getByRole("region", { name: "Soul Tree" })).toBeVisible();

  // Toggle light and dark themes
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  await rail.getByRole("button", { name: "Light mode" }).click();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
  await rail.getByRole("button", { name: "Dark mode" }).click();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
});

// One open session per owner and exam. Browsers in this run share the owner, so each project sits a
// different pack and they can run in parallel. A leftover session is only this project's own retry.
const EXAM_BY_BROWSER: Record<string, { subject: string; level: string; skill: string }> = {
  chromium: { subject: "Japanese", level: "Kana", skill: "Hiragana" },
  firefox: { subject: "Hindi", level: "Devanagari Script", skill: "Devanagari" },
  webkit: { subject: "Music Theory", level: "Foundations", skill: "Notation" },
};

// Pull requests run only the Chromium project, so validate every browser's exam fixture against the
// real Exams UI here. A curriculum rename then fails the PR instead of breaking main on Firefox/WebKit.
test("every browser exam target exists in the shipped Exams UI", async ({ page }) => {
  await pairHere(page);
  await page.getByRole("navigation", { name: "Main" }).getByRole("button", { name: "Exams" }).click();
  await expect(page.getByRole("heading", { name: "Exams" })).toBeVisible();

  for (const target of Object.values(EXAM_BY_BROWSER)) {
    const exam = page.getByRole("region", { name: target.subject });
    await expect(exam).toBeVisible();
    await exam.getByRole("combobox", { name: "Level" }).selectOption({ label: target.level });
    await expect(exam.getByRole("button", { name: target.skill, exact: true })).toBeVisible();
  }
});

test("an exam is graded by the bridge and survives a reload", async ({ page, browserName }) => {
  const chosen = EXAM_BY_BROWSER[browserName];
  if (!chosen) throw new Error(`No exam pack assigned to ${browserName}`);
  await pairHere(page);
  const openExams = () =>
    page.getByRole("navigation", { name: "Main" }).getByRole("button", { name: "Exams" }).click();
  const exam = page.getByRole("region", { name: chosen.subject });
  await openExams();
  await expect(page.getByRole("heading", { name: "Exams" })).toBeVisible();
  const resume = exam.getByRole("button", { name: "Continue your exam" });
  await expect(resume.or(exam.getByRole("button", { name: "Find my level" }))).toBeVisible();
  if (await resume.isVisible()) {
    await resume.click();
    await page.getByRole("button", { name: "Stop", exact: true }).click();
    await page.getByRole("button", { name: "Done" }).click();
  }

  await exam.getByRole("combobox", { name: "Level" }).selectOption({ label: chosen.level });
  await exam.getByRole("button", { name: chosen.skill, exact: true }).click();
  await expect(page.getByText("question 1 of 10")).toBeVisible();
  const typed = page.getByLabel("Your answer");
  if (await typed.isVisible()) {
    await typed.fill("zzz");
    await page.getByRole("button", { name: "Answer", exact: true }).click();
  } else {
    await page.getByRole("button", { name: "I don't know" }).click();
  }
  await expect(page.getByRole("status").filter({ hasText: "The answer is" })).toBeVisible();

  await page.reload();
  await openExams();
  await exam.getByRole("button", { name: "Continue your exam" }).click();
  for (let n = 2; n <= 10; n++) {
    await expect(page.getByText(`question ${n} of 10`)).toBeVisible();
    await page.getByRole("button", { name: "I don't know" }).click();
    await page
      .getByRole("button", { name: "Next" })
      .or(page.getByRole("button", { name: "Done" }))
      .click();
  }
  await expect(exam.getByRole("button", { name: "Find my level" })).toBeVisible();
  await expect(
    page.getByRole("button", { name: new RegExp(`${chosen.skill} check, ${chosen.level}`) }).first(),
  ).toBeVisible();
});

test("Dharma calendar plans an untimed errand and a daily routine", async ({ page, browserName }) => {
  await pairHere(page);
  const calendar = page.getByRole("region", { name: "Dharma calendar" });
  await calendar.getByRole("button", { name: "Week", exact: true }).click();
  const additions = calendar.getByRole("button", { name: /^Add on / });
  await expect(additions).toHaveCount(7);
  await additions.first().click();
  const errand = unique(browserName, "Collect parcel");
  await page.getByLabel("Title").fill(errand);
  await page.getByLabel("Kind").selectOption("errand");
  const monday = await page.getByLabel("Date (optional)").inputValue();
  expect(monday).toMatch(/^\d{4}-\d\d-\d\d$/);
  await page.getByRole("button", { name: "Add task", exact: true }).click();
  await expect(calendar.getByText(errand, { exact: true })).toBeVisible();
  await expect(calendar.getByRole("listitem").filter({ hasText: errand })).toContainText("Anytime");
  await additions.first().click();
  const gym = unique(browserName, "Gym");
  await page.getByLabel("Title").fill(gym);
  await page.getByLabel("Kind").selectOption("routine");
  await page.getByRole("combobox", { name: "Repeat", exact: true }).selectOption("interval");
  await expect(page.getByLabel("Starts on")).toHaveValue(monday);
  const sunday = new Date(`${monday}T12:00:00Z`);
  sunday.setUTCDate(sunday.getUTCDate() + 6);
  await page.getByLabel("Ends on").fill(sunday.toISOString().slice(0, 10));
  await page.getByRole("button", { name: "Add task", exact: true }).click();
  await expect(calendar.getByText(gym, { exact: true })).toHaveCount(7);
  await calendar.getByRole("button", { name: "Next Week" }).click();
  await expect(calendar.getByText(gym, { exact: true })).toHaveCount(0);
  await calendar.getByRole("button", { name: "Today", exact: true }).click();
  await calendar.getByRole("button", { name: "Day", exact: true }).click();
  await expect(calendar.getByText(gym, { exact: true })).toHaveCount(1);
});

test("a yoga task shows in both of its categories, and one of them can be switched off", async ({
  page,
}, info) => {
  const shot = async (name: string) => {
    if (process.env.E2E_SHOTS) await page.screenshot({ path: `${process.env.E2E_SHOTS}/${name}.png` });
  };
  const nav = page.getByRole("navigation", { name: "Main" });
  const title = unique(info.project.name, "Yoga");
  await pairHere(page);
  const headers = { Authorization: `Bearer ${await storedCredential(page)}` };
  const post = async (url: string, data: object) => {
    const answer = await page.request.post(url, {
      headers: { ...headers, "Idempotency-Key": `${title} ${url} ${JSON.stringify(data)}` },
      data,
    });
    expect(answer.ok(), await answer.text()).toBe(true);
    return answer.json();
  };
  // "Yoga" is an everyday phrase the tree knows, so this needs no classifier. It gives the node to pick.
  const known = await post("/api/tasks", { title: "Yoga", kind: "task" });
  const task = await post("/api/tasks", {
    title,
    kind: "routine",
    routine: { kind: "weekly", count: 3 },
    tag_id: known.classification.tag_id,
  });
  await post(`/api/tasks/${task.id}/complete`, {});
  await page.reload();
  await goToDharma(page);
  const card = page.getByTestId(`task-${task.id}`);
  await expect(card).toContainText("Physical + Mental · Yoga");
  await shot("1-today");

  await nav.getByRole("button", { name: "Soul Tree" }).click();
  await page.getByRole("button", { name: "List", exact: true }).click();
  const list = page.getByRole("list", { name: "Soul Tree canopy list" });
  await expect(list).toBeVisible();
  await shot("2-list");
  await expect(list).toContainText("1 linked");
  await page.getByRole("button", { name: "Expand tier" }).click();
  await shot("2b-list-open");
  await list.getByText("linked from Physical").first().click();
  const inspector = page.getByRole("complementary", { name: "Inspect Yoga" });
  const split = inspector.getByRole("region", { name: "Where its points go" });
  await expect(split).toContainText("Builds Physical and Mental. Points are split equally.");
  // Other browsers add yoga to the same database, so this only looks for both shares.
  await expect(split).toContainText(/Physical [1-9]/);
  await expect(split).toContainText(/Mental [1-9]/);
  await shot("3-page");
  await page.getByRole("button", { name: "Tree", exact: true }).click();
  await page.waitForTimeout(process.env.E2E_SHOTS ? 2500 : 0);
  await shot("4-tree");

  const toggle = inspector.getByRole("checkbox", { name: `Count ${title} as Mental too` });
  await expect(toggle).toBeChecked();
  await toggle.click();
  await expect(toggle).not.toBeChecked();
  await shot("5-switched-off");
  const saved = await (await page.request.get(`/api/tasks/${task.id}`, { headers })).json();
  expect(saved.soul_tree_paths).toHaveLength(1);
  expect(saved.soul_tree_paths[0].second_home.linked).toBe(false);

  await toggle.click();
  await expect(toggle).toBeChecked();
  await goToHistory(page);
  await expect(
    page.getByRole("listitem").filter({ hasText: title }).getByText("Physical + Mental", { exact: true }),
  ).toBeVisible();
  await shot("6-history");
});
