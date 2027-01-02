# Changelog

## Unreleased

**The import folder page survives a busy ledger**

A page load reconciles the folder with the ledger (`datavault.api.import_queue.artifact_queue`).
Under MariaDB lock contention with a running import, its ledger writes used to hold row locks for
the whole request and fail with MySQL 1205 (*Lock wait timeout exceeded*) — a 500 on the import
page and, after the panel retried, server timeouts.

- **Short transactions on the discovery path**: each ledger insert and update commits as it is
  written, releasing its row lock before the rest of the scan and before the worker needs it.
- **Fail fast, degrade gracefully**: MariaDB's session lock wait is shortened to 5 s for the
  reconciliation and restored afterwards. A contended informational refresh (`last_seen`) is
  skipped; a contended state change retries once in a fresh transaction, and if still blocked the
  page renders with a notice instead of a 500.
- **No hourly write storm**: `last_seen` refreshes are capped at 200 rows per page load, oldest
  first, so an idle folder no longer rewrites every row on the first visit after an hour.
- A raw lock wait or deadlock response now shows an actionable hint in the import panel.

Tests: `datavault/tests/test_import_ledger.py`, `datavault/tests/js/discovery_model.test.mjs`.

## 2.6.1 — 2026-12-27

The real run that prompted 2.6.0 also showed the other half of the problem: ten hours in, the worker
reached its twelve-hour limit, two lanes froze at a slice boundary, the job kept saying `running`, and
every button refused to touch it. A slow row is survivable; an import that can be neither finished nor
resumed is not.

**A dead worker is now a few seconds, not a lost import**

- **A slice that fails is retried from its own cursor.** A lost connection, a deadlock that outlasted
  the retry, a database error: the lane reconnects, the slice goes back where it stopped, and a lane —
  or a replacement the supervisor starts — carries on. Three attempts per slice, each one logged.
- **A slice that cannot be finished fails the job and names its rows.** No slice is left looking busy,
  and the message says which row ranges were not reached and that resuming continues from there.
- **The worker's time limit is a backstop.** The budget follows the work (six times the rows at the
  slowest measured rate, two hours to two days), and the job hands over to a fresh worker five minutes
  before it — same job id, every lane's cursor kept. A 1.2-million-row artifact gets 48 hours.
- **A job whose worker vanished can be taken over.** After three minutes without a heartbeat, resume
  adopts the slices instead of refusing, and cancel finishes it at once.
- Folder imports get the same budget: the ledger already counted the rows, so a request's worker limit
  is the sum of its files rather than a fixed twelve hours.

**Cheaper batches**

- **One query per field per batch**: the values of a whole batch are resolved with a single `IN (…)`
  before its first row is written, using the same exact-match rule as the per-row lookup and leaving
  ambiguous values to it.
- **One savepoint per batch instead of one per row**: a failing row still costs only `ROLLBACK TO`,
  and no `RELEASE` round trip is paid for the rows that succeeded.

Docs: §2.12 (what a batch costs), §2.14 (restarts, hand-over, taking a job over). Arabic complete
(741 rows). Tests: 454 passed / 102 skipped / 1,133 subtests, plus 66 JavaScript tests.

## 2.6.0 — 2026-12-27

The console from a real run said 24 rows per second: 41 milliseconds a row, with eight lanes already
busy. The row itself was the problem — thirty-odd queries for a few hundred bytes of data, most of
them asking the same questions the previous row had asked — and a folder import that marked five
hundred files "Importing" at one click, so a worker that died stranded all five hundred.

**Speed**

- **A lane remembers what it found.** Each lane opens a lookup cache: a value it has already resolved
  to a specialised record is answered from memory. Measured with the value lookup stubbed, 20,000 rows
  over 500 distinct values — the shape of a real artifact — **20,000 lookups → 500 queries**, 109 ms →
  43 ms, 19,500 lookups answered from memory. In production each of those was a round-trip.
- **A failed match is remembered until the next write.** A row with identifying values that match
  several Entries fails, and the next row with the same values now fails without the two joined
  queries. The answer is retracted the moment the import writes anything.
- **The import asks for the name, not the document.** `_save_entry(full=False)` skips reading the
  Entry back with every link resolved and every value permission checked, and the provider returns a
  handle that loads the document only if someone looks at it — two full document reads per row gone.
- Nothing is cached across requests: a cache exists only for the length of an import (per lane, or
  for an inline run), a miss is never remembered, and a Desk page keeps reading the database. The
  job's closing log line reports what the cache saved.

**Scale**

- **`Queued` is a state of its own.** Clicking **Import all waiting** reserves the rows; the worker
  claims each file as it starts it. One file says `Importing` at a time, the rest say `Queued`, a
  second click finds nothing left to reserve, and a dead worker strands one file instead of five
  hundred. The sweep releases a reservation whose job never ran, with its own message.
- **New Select option on Datavault Import Artifact** — run `bench migrate` after updating.

Docs: §2.12 (where a row's time goes) and §3.5 (queued, importing, imported). Arabic complete (736
rows). Tests: 440 passed / 102 skipped / 1,128 subtests, plus 63 JavaScript tests.

## 2.5.3 — 2026-12-27

A real import folder — two hundred artifacts, the largest half a billion rows — found the two costs
2.5.2 left in place. Both were still on the page-load path.

- **A file nobody touched is no longer opened.** The ledger's rows go into the scan, and a file whose
  fingerprint and size still match is answered from them: two hundred 20 MB artifacts reconcile in
  **66 ms warm** (361 ms cold) with **no `sqlite3` connection at all**, however large the folder is.
- **Row counts are read only while they are cheap.** `COUNT(*)` counts b-tree entries, so it costs
  what the file's pages cost and cannot be interrupted halfway: 36 ms on a 176 MB / four-million-row
  artifact, minutes on a twenty-gigabyte one. A file above `datavault_import_count_rows_max_mb`
  (default **128 MB**, `0` disables the bound) is not counted; its row count stays unknown until the
  import reports the rows it processed. The file is still read, identified, and offered.
- **One scan serves the page load.** The panel used to scan once for its own counts and once more
  inside the sync; both now go through `scan_folder()`, so the folder is walked once per refresh.
- The ready list breaks ties on the newest artifact, because a row count is only known for the files
  that were cheap to count.

## 2.5.2 — 2026-12-27

A folder big enough to make the request time out turned the panel into a 504 loop: every page load
scanned the whole folder, the page polled it again every few seconds while it watched an import, and
a scan asked the database once per file. On a mounted or enormous folder those three together are
enough to exhaust the workers, and the browser shows a gateway timeout instead of a list.

- **A poll no longer scans.** `artifact_queue(refresh=0)` is answered from the ledger alone; only a
  page load, **Scan now**, and the hourly sweep read the disk. Measured: 60 ms → **1.3 ms** per poll
  on 300 files, and the panel stops hammering a slow folder.
- **The ledger is read in one query, not one per file.** The rows a scan is about to reconcile
  arrive in a single `get_all`, and duplicates are matched from one map of imported fingerprints.
  Measured: **302 queries → 4** for a 300-file folder.
- **The scan has a time budget** (`datavault_import_scan_seconds`, default 20, `0` to disable), and
  it opens files **newest first**. A scan that runs out of time lists what it did not reach instead
  of failing: those files are marked deferred, keep whatever state the ledger already has, and a
  never-seen file waits for the next scan rather than being called unsupported. The page says the
  list is partial.
- **`COUNT(*)` is read only for a file that is new or has changed**, so a scan on its own no longer
  walks every artifact's table.
- **The panel backs off**: after a failed scan it retries in 5 s, then 10, 20, 40, and at most a
  minute. A 504 is named for what it is — *"The server gave up waiting for the folder scan"* — with
  the two settings that fix it, instead of being printed as an import error.


## 2.5.1 — 2026-12-27

A compatibility fix for the one deployment that broke the folder panel: an app whose
`api/import_queue.py` is newer than its `db_import.py` — a checkout updated by copying files over an
older one, or a pull that left a locally modified `db_import.py` behind. Every folder endpoint then
failed at import time with *"cannot import name 'require_import_permission'"*, which says nothing
about what to do, and the panel showed that traceback instead of its list.

- **The permission check is resolved at call time.** `import_queue` asks the module for
  `require_import_permission` and falls back to the private `_require_import_permission` that every
  build since 2.1 has — the same function under an older name. A build with neither answers with
  *"This build is only partly updated … Run bench update (or git pull in apps/datavault), then bench
  restart."* instead of an ImportError.
- **The panel names the deployment problem.** A page that knows endpoints its server has never
  heard of (`cannot import name`, `No module named`, `has no attribute`, `Failed to get method`) now
  says *"The page is newer than the running server. Run bench update, then bench restart, and
  reload this page."*, both for the folder panel and for the capacity line that already had this
  heuristic.
- No behaviour change for a consistent install: same endpoints, same permission, same states. One
  translated string removed, two added.


## 2.5.0 — 2026-12-27

The import stops needing a filename. Point it at a folder and it finds every database in it,
proves each file is one of its own artifacts, imports what you approve, and remembers what it did
— including the files that were deleted afterwards.

**One new DocType, no change to the import contract.** `Datavault Import Artifact` is the ledger
(one row per file), so a site that migrates gains a small table and nothing else: the artifact
format, `frappe_import` columns, import types, and validation are untouched, and MariaDB and
PostgreSQL both store it through the ORM with no database-specific SQL.

- **Discovery instead of typing a path.** `artifact_scan.py` walks a folder (depth 3, 2,000 files),
  skips symlinks, hidden files, and in-flight sidecars (`-wal`, `-shm`, `.part`, `.crdownload`),
  and decides what each file is from its header and schema: a Datavault artifact, another SQLite
  database, or not a database. Every database is opened `mode=ro` with `PRAGMA query_only`, so a
  scan can never write — or block — the organizer's copy in progress. A file being written is
  reported as *locked*, not as broken.
- **Imported means imported.** The ledger stores the path (unique key), a cheap fingerprint (size
  plus both ends of the file) recomputed on every scan, and the content hash computed during the
  import. An imported artifact is never offered again; a copy elsewhere in the folder is matched
  to the original (`duplicate_of`); a re-exported file returns as **Changed** and is re-offered for
  an upsert; a file that comes back unchanged is recognised, not re-imported.
- **Deleted sources are a state, not an error.** A file deleted after its import becomes
  **Missing**: it leaves the waiting list, keeps its import date, and says so on the page. A file
  that returns is restored to **Imported** without a second import, and an import that reaches for
  a vanished file fails with *"The file is no longer in its folder: …"* instead of a traceback.
- **Claimed before queued.** A row is marked `Importing` before the job is enqueued, so a double
  click, a second operator, or a page refresh cannot import the same file twice; a claim that never
  reports back is released after six hours by the sweep with *"The import did not report back"*.
- **The page grows a folder section.** **Datavault Import** now lists what is waiting, what has
  been imported, what was deleted, and what is not importable, with **Scan now**, **Import all
  waiting**, per-row **Import** / **Import again** / **Forget**, and **Use in the form** for the one
  file you want to dry-run by hand. The panel polls while a discovered import runs, so the row
  turns *Imported* without a refresh.
- **Hourly, if you want it.** `datavault_import_auto` = `1` records new files and logs the queue;
  `2` also enqueues them on the `long` queue. Absent means nothing runs, and a site with no folder
  configured logs nothing.
- **Five endpoints, one permission.** `artifact_queue`, `artifact_detail`, `import_artifacts`,
  `forget_artifact` (and the queued `run_claimed_imports`) all check the same `import` right as the
  manual path, and the folder is confined: no `..`, no absolute escapes, no symlinks.
- **Tests that mean it.** 18 ledger tests and 16 queue tests run without a bench against real
  SQLite files and a stubbed site, 5 more run on a bench (import, deletion, restoration, forgetting,
  the sweep), and 12 `node --test` cases cover the panel's rules. New strings are translated into
  Arabic (`ar.po` and the generated `ar.csv`), and the workspace links the ledger list view.


## 2.4.0 — 2026-12-27

No DocType, column, validation, or import-contract change. This release finishes the roadmap the
audit left open: an operator surface you can reach without a dotted path, the measurements the
performance items were waiting for, and a component seam that makes the console's chart logic
testable.

- **`bench datavault status | cleanup | purge`.** `status` prints the same report
  `verify_install` does and **exits 1** when the site is incomplete, so a deploy script can gate on
  it; `cleanup` and `purge` wrap the two maintenance functions and are dry runs unless `--apply`.
- **A Vault Health page** (`/desk/vault-health`, linked from the workspace) renders that report on
  the Desk: documents, Studio app and pages, indexes, the Arabic catalogue, and a row count per
  surface. New strings are translated.
- **A privacy switch** — `set-config datavault_hide_values_from_global_search 1`, then migrate —
  takes Datavault's saved text out of the awesome bar. Off by default; removing the key restores
  the previous behaviour on the next migrate.
- **Opt-in scheduled maintenance** (`datavault/tasks.py`): nothing runs until
  `datavault_maintenance` is set. `1` reports to the log, `2` also deletes; both cleanups keep their
  dry-run reporting.
- **The query budget is a test, not a hope** (PERF-003): a search page is two statements plus one
  batched lookup per 200 value names, and the build fails if either starts to scale with rows.
- **Cold paint is pinned** (PERF-002): six counts and four charts, asserted, so a seventh card is a
  decision rather than an accident.
- **The export ceiling is a number** (PERF-001): `scripts/export_benchmark.py` times the three
  encoders at 10,000 rows (CSV ~54 ms, JSON ~22 ms, XLSX ~1.0 s / 482 KB base64), and
  `docs/PERFORMANCE.md` separates what was measured from what is assumed.
- **`scripts/build_arabic_catalog.py`** regenerates `translations/ar.csv` from `locale/ar.po`, and CI
  refuses a stale copy.
- **MAIN-001, first seam**: the console's chart, label, and sort logic moved into
  `console_model.js` and is covered by `node --test`; the remaining template split is documented in
  `docs/AUDIT.md` rather than half-done.

## 2.3.3 — 2026-12-27

No DocType, column, validation, or import-contract change. Two surfaces that shipped in 2.3.x
never reached an installed site, and this release is what puts them there.

- **The six number cards, the four Dashboard Charts and the Vault Dashboard were never
  imported.** Two framework rules, not one. `frappe.model.sync` walks `IMPORTABLE_DOCTYPES` and
  reads Number Card and Dashboard Chart from neither that list nor the app root —
  `sync_dashboards` still expects the pre-export names (`number card/`, `dashboard chart/`),
  while this app ships the export layout. `hooks.importable_doctypes` now names those two, so
  the cards and charts arrive on every migrate, before the dashboard that links them. The
  Dashboard itself needed its folder renamed: `remove_orphan_entities` deletes a standard
  Dashboard unless its file sits under a folder matching `*_dashboard`, so a dashboard imported
  from `dashboard/` was created by the sync and deleted by the reaper in the same migrate. It
  lives in `datavault_dashboard/` now, which is also where `sync_dashboards` looks.
- **The Studio app needs frappe's studio frontend installed before it can be built.** That
  frontend, `apps/frappe/studio/frontend`, is a standalone Node package with its own lockfile; a
  fresh bench has no `node_modules` there, so `yarn build-studio-app` exits 1, the builder raises
  `StudioAppBuildError`, and `bench build` fails with it. README says to run `yarn install` there
  once per bench, and CI does the same before `bench build`.
- **The Studio app was never imported, because it sat inside the Python package.** The exported
  app was in `datavault/studio/`, and `frappe.studio.sync` reads
  `get_app_source_path(app, "studio")` — one level above the package, the app's source root. So
  no migrate imported it, no build bundled it, and `/vault` answered 404 on every site however
  many times the site was migrated. It lives in `studio/vault/` now, and
  `test_fixture_import.py` refuses an export inside the package.
- **The Studio pages could not be reached at `/vault`.** A page's stored `route` is relative to
  the app route — the built app mounts at `createWebHistory('/' + app.route)` and matches
  `/import` after that base — but both pages stored `/vault/import` and `/vault/home`, i.e. the
  app route twice. They are `/import` and `/home` now, so `/vault` opens Vault Home and
  `/vault/import` opens Import Cockpit. The pages were already `published`, so this was the
  whole of the routing defect.
- **`bench --site <site> execute datavault.checks.verify_install`** answers whether a site has
  everything this app ships: the standard documents by name, the Studio app and its pages with
  their published state, the search indexes, and the Arabic catalogue. It only reads, and it
  returns `ok` for a deploy script to check. This is the question both failures above asked in
  a browser and could not answer.
- **Index creation no longer fails a migrate.** `ensure_search_indexes` runs from `after_install`
  and `after_migrate`, so a database user without DDL rights used to abort the upgrade. Each
  statement now runs in its own transaction, a failure is logged with the database's error and
  printed as a runnable statement, and `strict=True` keeps the re-raise for the CI database
  jobs. The real reason `pg_trgm` could not be enabled is logged too, instead of only the
  generic "not available" line.
- **`README` gains the step that creates all of it.** Installation and Upgrading now say, in
  bold, that `bench --site <site> migrate` is what creates the standard documents and the Studio
  app, and Upgrading adds `verify_install` as the step that proves it.
- `datavault/tests/test_fixture_import.py` is the guard for the first defect: it carries
  Frappe's `IMPORTABLE_DOCTYPES` and `APP_ROOTED_DOCTYPES` and fails when a shipped fixture
  folder is read by neither and by no hook, checks that each hooked doctype ships documents with
  `is_standard: 1`, and refuses a Studio page route that repeats its app route. Removing the
  hook fails it with exactly `dashboard`, `dashboard_chart`, `number_card`.
- `datavault/tests/test_install_checks.py` and `datavault/tests/test_index_install.py` cover the
  check and the non-fatal index path against fake sites, so both keep working without a bench.
- `datavault/tests/browser/studio.test.mjs` proves the routing fix where it can actually be
  seen: `/vault` and `/vault/import` answer 200, `window.app_pages` holds the pages the migrate
  imported, `app_home` names one of them, no stored route repeats the app route, and the deep
  link keeps its path with no page errors.
- CI's source job now runs the stub tests under `--cov=datavault --cov-fail-under=74`: a floor,
  not a target, so a module that stops being covered at all cannot arrive unnoticed.
- **Proved on CI, on six benches.** MariaDB 10.11/11.4/11.8 and PostgreSQL 14/16/18 each install the app,
  migrate, run the suite, drive the Desk and Studio surfaces in a real browser, and print `verify_install`:
  18/18 standard documents, the `vault` Studio app installed with both pages published, 12/12 search indexes,
  the Arabic catalogue present.
- The direction guard (Arabic is right-to-left) now skips built output — `public/app_builds/` is what
  `bench build` writes, and its minified CSS is not source.

## 2.3.2 — 2026-12-27

No DocType, column, or validation change, and no change to how a row is imported. Two errors
from a live site's console, and the guard that keeps the first one from recurring.

- **A quoted artifact path named nothing.** A path pasted from a shell command arrives with its
  quotes, and resolving them literally turned an absolute path into a relative one, so a file
  that exists was reported as missing:
  `The SQLite artifact does not exist: sites/"/home/frappe/artifacts/import.sqlite"`. One layer
  of matching quotes and a leading `~` are now part of the accepted input, and a directory is
  refused as a directory rather than as a missing file.
- **A page newer than the running worker said so in the wrong words.** Calling a method the
  running server does not have yet — the worker still holds the module it imported before
  `bench update` — answers 417 with `Failed to get method for command … has no attribute …`. The
  capacity panel now turns that into the remedy (*run `bench restart`, and `bench update` if it
  persists*) instead of leaving the raw validation error in the form.
- `datavault/tests/test_api_contract.py` is the guard: every `datavault.<module>.<function>` the
  Vue pages, the Desk pages, and the Studio API resources call must resolve to a
  `@frappe.whitelist()` function in that module's source, read with `ast` so it needs no bench.
  It lists the importer's eleven methods rather than sampling them, ignores a
  `datavault.search.preferences` localStorage key, and its negative control was exercised:
  renaming one call site failed it with the file and the method that disagree.

## 2.3.1 — 2026-12-27

Test-only release. No product code, no DocType, column, validation, or search change; the
version moves so an installed site and the tag agree.

The 2.3.0 merge turned `main` red in `Server (postgres 14)` on a test that had passed on the
pull request. `_DatabaseTestCase.names()` fetched one page of 200 rows and asserted that its
length equalled the reported `total`, but `total` counts matches across the whole site, not the
test's forty rows. A random term that matched 214 rows made the two disagree (`214 != 200`), so
the equivalence suite failed on whichever database had accumulated that many matches.

- `names()` now walks the pages the way a caller does — bounded at twenty — and still holds the
  API to its own count: the union of the pages must equal `total`. A page that repeats or drops
  a row is still caught, and a result set larger than the walk fails with a message that says how
  many rows it reported instead of passing vacuously.

## 2.3.0 — 2026-12-26

No DocType, column, or validation changes, and no change to how a row is imported or searched.
This release is about the surfaces: every view, page, and dashboard the app ships is one click
from the Workspace, and the same read-only view of the vault exists as a Frappe Studio app.

- **A shortcut for every surface.** The workspace goes from 5 shortcuts to 17: new entry, all
  entries, drafts, submitted entries, Excel import, the database importer, advanced search, the
  Vue console, the Vault dashboard, and one list per value DocType. Filtered shortcuts use the
  framework's `stats_filter`, so the count under the shortcut and the list it opens are the same
  filter — and both go through `frappe.client.get_count`, which checks read permission.
- **More of the same widgets.** Four new number cards (submitted entries, URL, password, and
  email values, each with a monthly percentage stat), two new charts (entries over time as a
  monthly time series, and entries by domain), two new quick lists (recent drafts, recent URL
  values), and a standard **Vault Overview** dashboard that gathers all of it. The domain chart
  replaced a document-status chart: `docstatus` is a real column, but Frappe's chart `get` reads
  the grouped column's fieldtype and raises on it, which the bench test caught.
- **A Frappe Studio app.** `studio/vault/` is a standard Studio app with two pages: **Vault
  Home** (`/vault/home`) and **Import Cockpit** (`/vault/import`). Both read the existing
  whitelisted methods — `list_database_import_jobs` and `frappe.client.get_list` — show the
  current user's imports with their counters, clock, rate, and failures, and open the Desk
  surfaces with plain URLs. `bench migrate` imports the app (`frappe.studio.sync.after_migrate`)
  and `bench build` bundles it; a production site serves it and cannot edit it, which is
  Studio's design. The importer keeps its engine and its controls on the Desk page.
- **The sidebar knows about them.** The module sidebar gains the Vault dashboard, a filtered
  Draft Entries link (`route_options`), the Vault Studio app, and the Studio import cockpit.
- **`docs/DESK_SURFACES.md`** maps every surface to the Frappe v16 feature behind it, says why
  the interesting cases are shortcuts-to-pages rather than shortcuts-to-DocTypes, and lists the
  features that were considered and left out (Insights, Flow and its MCP endpoint, Web Forms,
  Server Scripts) with the reason.
- **The Arabic interface is complete, and a test proves it.** `datavault/locale/ar.po` carries 629
  messages — every string the Desk and Vue interfaces show — and `datavault/translations/ar.csv`
  beside it is the catalog Frappe v16 actually loads at runtime, so Arabic applies without a
  compile step. The extraction is Frappe's own: DocType names, field labels, descriptions, Select
  options and role names; workspace shortcut, link, card, chart, and quick-list labels plus the
  header and paragraph text; the sidebar; dashboards; print formats; and the Python, JavaScript,
  and Vue call sites. Two real bugs came out of it. The workspace's specification and permission
  text used a `text` block, which the Desk neither renders nor extracts (they are `paragraph`
  blocks now, and their text stays the English msgid because `Paragraph` renders
  `__(text)` — the whole stored HTML is the lookup key). And Studio page text turned out to be
  untranslatable in v16: a page's scope holds only its resources, variables, and `{toast, call}`,
  and `frappe/gettext/extractors/` has no Studio extractor, so a `{{ t('…') }}` binding there
  resolves to nothing. Those pages keep their literals verbatim, the tests refuse a translator
  binding there instead of letting the labels render blank, and the Desk surfaces carrying the
  same information are the translated route.
  `datavault/tests/test_translation.py` fails the build on a UI string with no entry, an entry
  with no string, a translation that changes its source's `{0}` placeholders or HTML tags, a CSV
  row that disagrees with the `.po`, a Studio page that binds a translator Studio does not have,
  or a physical `left`/`right` style — Arabic is
  right-to-left, so the app's styles use logical properties (`text-align: start`,
  `margin-inline-start`, `border-inline-start`) and the test refuses the others.
- `datavault/tests/test_desk_surfaces.py` is a bench-free guard on all of it: a shortcut, link,
  sidebar item, or dashboard that points at something renamed, a filter or chart over a column
  that no longer exists, a declared widget that is never placed, a page/Doctype/dashboard with
  no way in from the workspace, and a Studio page whose blocks, resources, bindings, routes, or
  `datavault.*` API resource names do not hold together.

## 2.2.0 — 2026-12-26

No DocType, column, or validation changes, and no change to how a single row is imported.
A 1.1-million-row run was moving at 25 rows/s — twelve hours — because one thread was
doing every row. It can now do several slices at once.

- **Worker lanes.** A job can import its rows in parallel slices: each lane is a thread
  with its own database connection and its own contiguous range of `row_id`, planned once
  and kept with the job. `import_database(..., worker_lanes=N)` and the Desk import form
  set it; 0 means "measure the server and decide".
- **The server decides, and says why.** `datavault/import_capacity.py` reads the cores and
  memory this process may use (cgroup-aware) and the database's connection limit and free
  connections, and returns every ceiling with its reason, the binding one, and the lane
  count they allow (default ceiling 8, hard maximum 16). New API
  `get_database_import_capacity`, also shown in the form.
- **Lanes are steerable.** `set_database_import_lanes` chooses the lanes for a paused or
  failed job; a running one must be paused first. Pause, cancel, and pacing still work
  across lanes: the supervisor owns the controls and the heartbeat, the lanes only import,
  and a paused lane keeps its cursor, so a resume never re-imports a row.
- **The page shows the pool.** One bar per lane with its own counts and failures, the
  lane count the job was given (measured or chosen), and the capacity panel with the
  server's own words for the number it recommends.
- `docs/DB_IMPORT_OPERATIONS.md` §2.12 covers choosing, changing, and measuring lanes, what
  each lane costs, why the import keeps four connections in reserve, and why that matters
  for the "Lost connection to server at 'reading authorization packet'" a busy site shows
  while a wide import runs.
- Internal: the batch writer is split into "import this batch" and "add its result to the
  job", so a lane and a single-threaded run share one implementation.
- Lanes are switched off under `bench run-tests`, where the runner keeps one connection's
  transaction and a second connection waits on this process's own locks until
  `LOCK_WAIT_TIMEOUT`. The slices then run one after another on one connection: the bench
  tests verify slicing, per-lane counters, and resume on a real site; the threads are
  verified in the source harness. §2.12 says which ceiling usually binds first
  (`tabSeries`, not the cores).

## 2.1.3 — 2026-12-26

No DocType, column, or validation changes, and no change to how a row is imported. From a
real 1,107,666-row run in which 69 rows failed and the page showed 69 identical lines.

- Count the failed rows by reason, not just list them. Every failure is tallied as it
  happens, across batches and pauses, and the status returns `failure_reasons` as
  `[{reason, count}]` sorted by count. The counts cover **every** failed row, including
  the ones past the 200-row detail cap, and at most 20 distinct reasons are reported with
  the remainder summed into "Other reasons", so one job cannot return an unbounded list.
- Show those reasons on the import page as chips (`62 × A URL that differs only in letter
  case…`) above the failed-rows table. A chip filters the table; a second click, or
  **Show all**, clears it. **Download CSV** writes the listed rows
  (`row_id, entry, source_record_id, source_path, source_line, reason`) for a spreadsheet.
- Document what that dominant reason means in `docs/DB_IMPORT_OPERATIONS.md` §2.11: the
  MariaDB collation keeps one spelling per value, so a case/accent/trailing-space variant
  of an already-imported URL or password is refused by design. The rows are duplicates,
  not data loss; PostgreSQL stores both.

## 2.1.2 — 2026-12-26

No DocType, column, or validation changes. Two fixes and one test, from a review of
2.1.1.

- Fix resuming a row-limited database import. A job started with `limit` and paused
  twice could no longer be resumed — it reported "reached its row limit" while rows of
  its cap were still unimported — because the cap was overwritten with what was left of
  it on every resume. The cap now belongs to the job for its whole life.
- Say when the artifact is locked instead of calling it unreadable. A copy still in
  flight, or a file on a busy share, now answers "locked by another process" rather
  than "not a readable SQLite database", which sent an operator looking for the wrong
  problem. An unknown format is still named, and no stored value is ever quoted.
- Refuse `set_database_import_pacing` on a finished import, instead of recording a pace
  nothing will use.
- Open the **Datavault Import** page in the browser test suite, so `bench build` and
  the page render are checked on a real site rather than only in a source test.

## 2.1.1 — 2026-12-26

No DocType, column, or validation changes, and no change to how a row is imported.

- Pin the artifact contract to its producer,
  [`record_parser`](https://github.com/RussellTCrivello/record_parser), whose
  `datavault organize` writes the SQLite file. The tests now build that file with the
  tool's own DDL and insert statement — integer `row_id` and `source_record_id`,
  `TEXT NOT NULL DEFAULT ''` on every other column, the provenance index, and the two
  audit tables — so a change in what the tool emits fails here, before a site is
  involved, instead of producing a half-read import.
- Read the producer's audit tables. The import page, behind **Check artifact**, and
  `inspect_database_api` report the organizer's own summary and the records it could
  not turn into rows (`missing_password`, `missing_identifier`). Both tables hold
  counts and reason codes only, never a stored value.
- Refuse an artifact whose `frappe_import` format marker this app does not know, with a
  message naming it. A future format may change what a column means rather than its
  name, so it is refused instead of being imported as if it were readable; an artifact
  without the audit tables (trimmed or hand-made) is read as before.

## 2.1.0 — 2026-12-26

No DocType, column, or validation changes: this release adds visibility and control
around the existing import paths.

- Import a whole database from a `datavault organize` SQLite artifact without the
  spreadsheet parser, with one transaction per batch, a recovering row savepoint, and
  the same provider validation as the Excel/CSV path.
- Watch a running import: every run publishes its state, counters, elapsed working
  time, throughput, and time left, plus a heartbeat that marks a silent worker as
  stale instead of slow.
- Pause an import gracefully. The rows in flight are committed before it reports
  `paused`, so resuming continues from the last committed row instead of repeating
  work; elapsed time stops while paused.
- Cancel an import, retry only the rows it reported as failed, and set or change a
  rows-per-second pace while it runs.
- Add the **Datavault Import** Desk page: a Vue page over the import API that polls the
  status about once a second, with a progress bar, live clock, counters, the failed-row
  table, and the pause, resume, cancel, retry, and pacing controls. It needs
  `bench build`.

## 2.0.0 — 2026-12-22

The first number changes because scripts that call the API with GET must use POST. No
DocType or column changes. See [Upgrading](README.md#upgrading).

- Test MariaDB 11.8, 11.4, and 10.11 and PostgreSQL 18, 16, and 14 with the same suite,
  including upgrade, backup, restore, and uninstallation. `docs/DATABASES.md` explains
  how to choose a database, what differs, and how to move entries to the other one.
- Speed up partial searches with very many matches on MariaDB. With 1,000,000 entries,
  one took 21 seconds and now takes 1.8.
- Refuse text with NUL characters or broken Unicode on both databases. MariaDB stored
  the former, and PostgreSQL failed with an unclear error.
- Treat IPv6 addresses that differ only in case as one address on PostgreSQL too.
- Fix errors for very high page numbers and for date filters at the limits of the calendar.
- Explain why an address such as `strasse@` is refused beside `straße@` on MariaDB. The
  message asked to try again, which could not succeed.
- Update and upsert imports no longer need an Entry ID. Rows find their entry by ID or
  by their other values, may list only the values that change, and are refused if they
  match several entries. Insert imports accept files with an ID column.
- Omitted values are now kept in an update import. Previously a row without a type had to
  repeat every value, and leaving one out could remove it from the entry.
- Add search indexes, created by `bench migrate`, and resolve search terms to values
  first. With 1,000,000 entries on PostgreSQL, a partial search took about 1.6 seconds
  and now takes about 10 ms.
- Read all rows of a search export with one search instead of one per 200 rows. A
  10,000-row export of a common term took 77 seconds with 1,000,000 entries, now 3.
- The search page stops counting at 1,000 results and shows `1000+`.
- Fix saving entries on large PostgreSQL sites. Each new email address or domain was
  compared with every stored one, 1.7 seconds per entry with 500,000 email addresses.
- Support all 56 credential combinations, including any non-empty combination
  of email, username, and phone identifiers with optional URL, domain, and IP.
- Refuse a password, username, URL, or unknown value that differs from an existing
  one only in case, accents, or trailing spaces. The entry was previously saved
  with a link to the existing, different value and no warning.
- Fix duplicating an Entry in the form and restoring a deleted Entry, which stored the
  password record's internal ID as the password. A new command finds and repairs
  affected entries. Copying an Entry in code with `frappe.copy_doc` is now refused.
- Fix background bulk creation, which never ran: every job failed on start and
  stayed `queued`.
- Encrypt queued bulk entries, so values no longer reach Redis, worker logs, or the
  Error Log in plain text.
- Stop rejected form saves from leaving unused value records behind, and keep the
  typed text in the form.
- Refresh PostgreSQL statistics in the benchmark, whose results were far too slow.
- Document the security limits that follow from the fixed plain-text password field.
- Fix exports with a row limit above 200 that is not a multiple of 200; they
  repeated some rows and left out others.
- Fix native report and Data Import Excel exports, and report CSV exports, that
  rewrote values containing `<` and `>`.
- Fix bulk retries that skipped entries whose original transaction was rolled
  back. Bulk status now reports `failed` jobs and an `updated_at` timestamp.
- Fix `exact_search` and `get_result_count`, which failed when called over HTTP.
- Treat quoted search text literally, including colons, parentheses, and spaces,
  and accept unquoted IPv6 addresses.
- Export from the console exactly the search whose results are shown.
- **Security:** stop HTML in a stored password from running as script in the
  suggestions of a Link field.
- **Security:** on PostgreSQL, stop two simultaneous saves of the same new password
  from writing it to bench's web and worker logs.
- Repeat writes that lose to a simultaneous one. On PostgreSQL most parallel creates
  failed; on both databases a conflict could undo earlier rows of a bulk request.
- Refuse HTML tags in non-password values, which Frappe rewrote silently, and accept
  usernames and other values containing `<` or `>` that are not tags.
- Ignore case when searching on PostgreSQL, as on MariaDB, now also in passwords.
- Turn off PostgreSQL's query compilation (JIT) for searches. With 100,000 entries it
  made a partial search take seconds instead of about 0.2 seconds.
- Fix date filters with a time zone, end times that excluded themselves, and "is
  empty" filters that matched values the user may not read.
- Keep values such as `'=x` intact through a CSV export and import, including the older
  Data Export tool, whose Excel files also changed values starting with `=` or
  containing HTML.
- Show PostgreSQL query plans in `explain_search`, which were redacted entirely.
- Add commands to delete unused value records and old Deleted Document copies.
- Extend Frappe's Data Import class instead of replacing it, so other apps can too.
- **API change:** methods that change data or receive stored values, including search
  and export, accept POST only.
- **API change:** `validate_entry` returns `not_checked` for unreadable fields.
- Record search exports in the Access Log.
- Let exact and prefix email and domain searches use their MariaDB index.
- Run CI against Frappe `version-16` with MariaDB and PostgreSQL, including
  concurrency and browser tests, on pushes to `main`, and run the stub-based
  and JavaScript tests that were previously skipped.

## 1.1.0 — 2026-12-19

- Add a complete Arabic gettext catalog and Frappe PO/MO compilation workflow.
- Translate Datavault backend validation, import, search, and export messages, as
  well as the Vue console, search, filter builder, and accessibility labels.
- Use Frappe theme colors in the console and respect the site's theme instead of
  overriding it based on the browser's operating-system preference.
- Fix gettext catalog metadata so Frappe and Babel can read and compile the PO file.

## 1.0.0 — 2026-12-18

First stable release of Datavault.

- Provide Datavault Entry management with permission-aware value resolution,
  search, native exports, and printing.
- Support CSV, XLS, and XLSX imports with per-row combination-type inference,
  standard value headers, and Frappe Data Import previews and logs.
- Preserve password text, including whitespace, and carriage returns in XLSX
  exports.
- Ignore Frappe's `__unsaved` row metadata and recognize the supported URL,
  domain, identifier, password, and IP combinations, including the full
  URL/domain/identifier/password/IP combinations.
- Automatically map the observed padded IPv4/IPv6 import header.
- Include regression tests and import/export audit evidence.
