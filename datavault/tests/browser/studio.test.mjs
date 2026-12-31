// Proves the Studio app reaches a real site: the app document and its pages are imported by
// `bench migrate`, `bench build` bundles them, and both URLs resolve.
//
//   DATAVAULT_URL=http://127.0.0.1:8000 node --test datavault/tests/browser/*.test.mjs
//
// The assertions are about routing, not pixels. A Studio page stores its route relative to the
// app route — the built app mounts at `createWebHistory('/' + app.route)` and matches the stored
// path after that base — so a page stored as `/vault/import` renders Not Found at
// `/vault/import`. That was the defect this file exists for, and it needs a migrated site to
// reproduce: `window.app_pages` is built from the Studio Page documents the migrate created.
import assert from "node:assert/strict";
import { after, before, beforeEach, test } from "node:test";

const { chromium } = await import(
  process.env.PLAYWRIGHT_MODULE || "playwright"
);
const base = process.env.DATAVAULT_URL || "http://127.0.0.1:8000";
const APP_ROUTE = "/vault";

// The site answers 500 to the first request after `bench clear-cache` while its caches warm, so
// the login is retried a few times; the body is kept because a 500 from Frappe carries the
// traceback that explains it.
async function login(context, base) {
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

let browser, context, page, pageErrors;

before(async () => {
  browser = await chromium.launch({
    executablePath: process.env.CHROMIUM_PATH || undefined,
    args: ["--no-sandbox"],
  });
  context = await browser.newContext({
    viewport: { width: 1400, height: 1000 },
  });
  await login(context, base);
});

after(async () => browser?.close());

beforeEach(async () => {
  await page?.close();
  page = await context.newPage();
  pageErrors = [];
  page.on("pageerror", (error) => pageErrors.push(error.message));
});

// The renderer writes these globals before the bundle boots (app_router.ts, `declare global`).
async function boot(route) {
  const response = await page.goto(`${base}${route}`, {
    waitUntil: "domcontentloaded",
  });
  assert.equal(response.status(), 200, `${route} must render, not 404`);
  await page.waitForFunction(
    () => Array.isArray(window.app_pages) && window.app_pages.length > 0,
    null,
    { timeout: 60000 }
  );
  return page.evaluate(() => ({
    app: window.app_name,
    route: window.app_route,
    home: window.app_home,
    pages: window.app_pages.map((entry) => ({
      name: entry.name,
      route: entry.route,
      title: entry.page_title,
    })),
  }));
}

test("the app root serves the imported Studio app", async () => {
  const state = await boot(APP_ROUTE);
  assert.equal(state.app, "vault");
  assert.equal(state.route, "vault");
  assert.ok(state.pages.length >= 2, "both pages were imported by the migrate");
  assert.ok(
    state.pages.some((entry) => entry.name === state.home),
    "app_home names one of the imported pages, which is what the root redirects to"
  );
  assert.deepEqual(pageErrors, []);
});

test("a page route is relative to the app route", async () => {
  const state = await boot(APP_ROUTE);
  const routes = state.pages.map((entry) => entry.route);
  const repeated = routes.filter(
    (route) => route === APP_ROUTE || route.startsWith(`${APP_ROUTE}/`)
    // The SPA strips APP_ROUTE before matching, so a stored route that repeats it can only
    // match a doubled URL. The editor never writes one; a hand-written export can.
  );
  assert.deepEqual(repeated, [], "no page route repeats the app route");
  assert.ok(routes.includes("/import"), `routes are ${routes.join(", ")}`);
});

test("the deep link opens the page it names", async () => {
  const state = await boot(`${APP_ROUTE}/import`);
  assert.equal(
    new URL(page.url()).pathname,
    `${APP_ROUTE}/import`,
    "the server rendered the app and the router kept the path"
  );
  const cockpit = state.pages.find((entry) => entry.route === "/import");
  assert.ok(cockpit, "the Import Cockpit page is imported and published");
  assert.equal(cockpit.title, "Import Cockpit");
  assert.deepEqual(pageErrors, []);
});
