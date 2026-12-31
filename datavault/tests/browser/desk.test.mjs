// Drives the real Desk in a browser. It needs a running test site and Playwright:
//   DATAVAULT_URL=http://127.0.0.1:8000 node --test datavault/tests/browser/*.test.mjs
// DATAVAULT_USER and DATAVAULT_PASSWORD default to Administrator and admin.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test, { after, before, beforeEach } from "node:test";

const { chromium } = await import(
  process.env.PLAYWRIGHT_MODULE || "playwright"
);
const base = process.env.DATAVAULT_URL || "http://127.0.0.1:8000";
const SCRIPT = "<img src=x onerror=window.datavaultXss=1>";

let browser, context, page, run, pageErrors, requests;

// The site answers 500 to the first request after `bench clear-cache` while its caches warm, so
// the login is retried a few times; the body is kept because a 500 from Frappe carries the
// traceback that explains it.
async function signIn(context, base) {
  let last = "";
  for (let attempt = 0; attempt < 5; attempt++) {
    const response = await context.request.post(`${base}/api/method/login`, {
      form: {
        usr: process.env.DATAVAULT_USER || "Administrator",
        pwd: process.env.DATAVAULT_PASSWORD || "admin",
      },
    });
    if (response.status() === 200) return;
    last = `${response.status()}: ${(await response.text()).slice(0, 800)}`;
    await new Promise((resolve) => setTimeout(resolve, 3000));
  }
  throw new Error(`login did not succeed: ${last}`);
}

before(async () => {
  browser = await chromium.launch({
    executablePath: process.env.CHROMIUM_PATH || undefined,
    args: ["--no-sandbox"],
  });
  context = await browser.newContext({
    viewport: { width: 1400, height: 1000 },
  });
  await signIn(context, base);
});

after(async () => browser?.close());

beforeEach(async () => {
  await page?.close();
  page = await context.newPage();
  run = Date.now().toString(36);
  pageErrors = [];
  requests = [];
  page.on("pageerror", (error) => pageErrors.push(error.message));
  page.on("request", (request) => requests.push(request.url()));
});

const count = (doctype) =>
  page.evaluate((name) => frappe.db.count(name), doctype);

const entry = (name) =>
  page.evaluate(
    (id) =>
      frappe
        .call("datavault.api.entries.get_entry", { name: id })
        .then((response) => response.message),
    name
  );

function assertNotInUrls(text) {
  const leaked = requests.filter((url) =>
    decodeURIComponent(url).includes(text)
  );
  assert.deepEqual(leaked, []);
}

async function type(fieldname, text) {
  const input = page
    .locator(`.frappe-control[data-fieldname="${fieldname}"] input:visible`)
    .first();
  await input.click();
  await input.fill("");
  await input.pressSequentially(text);
  await page.waitForTimeout(400);
  await page.keyboard.press("Escape");
}

async function openNewEntry(combinationType) {
  await page.goto(`${base}/desk/datavault-entry/new`);
  await page.waitForFunction(
    () =>
      window.cur_frm?.doctype === "Datavault Entry" && cur_frm.doc.__islocal,
    null,
    { timeout: 60000 }
  );
  await page.waitForTimeout(1000);
  await page.evaluate(
    (value) => cur_frm.set_value("type", value),
    combinationType
  );
  await page
    .locator('.frappe-control[data-fieldname="password"] input:visible')
    .first()
    .waitFor();
}

async function save() {
  await page.evaluate(() => {
    cur_frm.save().catch(() => {});
  });
  await page.waitForFunction(
    () => !cur_frm.is_new() && !cur_frm.is_dirty(),
    null,
    { timeout: 30000 }
  );
  await page.waitForTimeout(500);
  return page.evaluate(() => cur_frm.doc.name);
}

test("a rejected save stores nothing and keeps the typed text", async () => {
  await openNewEntry("USERNAME_PASSWORD_IP");
  const passwords = await count("Password Datavault");
  const usernames = await count("Username Datavault");
  await type("username", `rejected-${run}`);
  await type("password", `kept-${run}`);
  await type("ipv4_or_ipv6", "not-an-ip");
  await page.evaluate(() => {
    cur_frm.save().catch(() => {});
  });
  await page.locator(".modal.show").first().waitFor();
  assert.equal(await count("Password Datavault"), passwords);
  assert.equal(await count("Username Datavault"), usernames);
  assert.equal(await page.evaluate(() => cur_frm.doc.password), `kept-${run}`);

  // Bootstrap ignores a request to close a dialog that is still opening.
  await page.waitForTimeout(800);
  await page.evaluate(() => $(".modal.show").modal("hide"));
  await page.locator(".modal.show").first().waitFor({ state: "hidden" });
  await type("ipv4_or_ipv6", "10.0.0.1");
  const saved = await entry(await save());
  assert.equal(saved.password, `kept-${run}`);
  assert.deepEqual(pageErrors, []);
});

test("duplicating and editing an entry keeps passwords literal", async () => {
  await openNewEntry("USERNAME_PASSWORD");
  await type("username", `original-${run}`);
  await type("password", `secret-${run}`);
  const original = await entry(await save());

  await page.evaluate(() => cur_frm.copy_doc());
  await page.waitForFunction(() => cur_frm.is_new());
  await page.waitForTimeout(1500);
  const name = await save();
  const copy = await entry(name);
  assert.notEqual(copy.name, original.name);
  assert.equal(copy.password, `secret-${run}`);

  const literal = `  ${SCRIPT}${run} `;
  await type("password", literal);
  await page.evaluate(() => {
    cur_frm.save().catch(() => {});
  });
  await page.waitForFunction(() => !cur_frm.is_dirty(), null, {
    timeout: 30000,
  });
  assert.equal((await entry(name)).password, literal);
  assertNotInUrls(`secret-${run}`);

  // Suggestions list stored passwords; HTML in one must appear as text.
  await type("password", "<img");
  await page.evaluate(() =>
    cur_frm.fields_dict.password.$input.trigger("focus").trigger("input")
  );
  await page
    .locator(".awesomplete li, .awesomplete [role=option]", { hasText: SCRIPT })
    .first()
    .waitFor();
  assert.equal(await page.evaluate(() => window.datavaultXss), undefined);
  assert.deepEqual(pageErrors, []);
});

test("search shows text literally, exports it, and keeps it out of URLs", async () => {
  await page.goto(`${base}/desk/datavault-search`);
  const query = page.locator('[data-role="query"]');
  await query.waitFor({ timeout: 60000 });
  const secret = `${SCRIPT}find-${run}`;
  await page.evaluate(
    ([username, password]) =>
      frappe.call({
        method: "datavault.api.entries.create_entry",
        type: "POST",
        args: {
          data: { type: "USERNAME_PASSWORD" },
          values: { username, password },
        },
      }),
    [`searched-${run}`, secret]
  );
  await query.fill(`FIND-${run} OR searched-${run}`);
  await page.keyboard.press("Control+Enter");
  await page.locator("tr[data-row-name]", { hasText: secret }).waitFor();
  assert.equal(await page.evaluate(() => window.datavaultXss), undefined);

  await page
    .getByRole("button", { name: "Export", exact: false })
    .first()
    .click();
  const dialog = page.getByRole("dialog", { name: "Export search results" });
  const [download] = await Promise.all([
    page.waitForEvent("download"),
    dialog.getByRole("button", { name: "Export" }).last().click(),
  ]);
  const content = readFileSync(await download.path(), "utf8");
  assert.ok(
    content.includes(secret),
    "the export must contain the password unchanged"
  );
  assertNotInUrls(run);
  assert.deepEqual(pageErrors, []);
});

test("the console opens without errors", async () => {
  await page.goto(`${base}/desk/datavault-console`);
  await page.waitForFunction(
    () => document.body.innerText.includes("Datavault"),
    null,
    { timeout: 60000 }
  );
  await page.waitForTimeout(3000);
  assert.deepEqual(pageErrors, []);
});

test("the database import page opens without errors", async () => {
  await page.goto(`${base}/desk/datavault-import`);
  await page.waitForFunction(
    () => document.body.innerText.includes("Database import"),
    null,
    { timeout: 60000 }
  );
  await page.waitForTimeout(3000);
  const text = await page.evaluate(() => document.body.innerText);
  assert.match(text, /Start an import/);
  assert.match(text, /Recent imports/);
  assert.deepEqual(pageErrors, []);
});
