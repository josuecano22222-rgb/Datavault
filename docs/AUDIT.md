# Datavault — independent technical audit, 2026-12-27

**Scope:** the app as shipped at `main` = `f487146` (release **2.3.2**, `__version__ = "2.3.2"`), plus the two
failures reported from a live site (`127.0.0.1:8000`). **Method:** source reading, static analysis of this
repository, and reading of the Frappe v16 framework sources that execute this app's fixtures. No behaviour
was changed during the audit; the only file this audit adds is this report.

**labelling.** Every finding carries an evidence label:

| Label | Meaning |
| --- | --- |
| `verified-repo` | established from this repository's files, reproducible with a command |
| `verified-frappe` | established from Frappe v16 source (quoted function/line), i.e. how the framework will treat this app's files |
| `reported` | observed on the operator's live site, reproducible there |
| `unverified` | plausible, but proving it needs a bench this sandbox does not have |

---

## الملخّص التنفيذي (Arabic executive summary)

خطآن ظهرا على موقعك، وقد حدّدت السبب الجذري لكل منهما من مصدر Frappe v16 نفسه:

1. **«No dashboard named Datavault Overview»** — عيب حقيقي في التطبيق. بطاقات الأرقام والرسوم ولوحة المعلومات
   موجودة في الملفات لكن **لا يستوردها `bench migrate`**، لأن Frappe v16 يستورد فقط أنواعًا محدّدة
   (`IMPORTABLE_DOCTYPES`) ولا تشمل `Number Card` ولا `Dashboard Chart` ولا `Dashboard`؛ والمستورد الوحيد
   لها (`sync_dashboards`) يقرأ أسماء مجلدات قديمة بمسافة (`number card/`, `dashboard chart/`,
   `<module>_dashboard/`) لا نستخدمها. النتيجة: 11 مستندًا معياريًا غائبًا عن كل موقع: 6 بطاقات + 4 رسوم + اللوحة.
   **الإصلاح سطر واحد** في `hooks.py`: `importable_doctypes = ["Number Card", "Dashboard Chart", "Dashboard"]`.
2. **`/vault` و`/vault/import` ترجعان 404** — ليست عيبًا في الراوت، بل **خطوة نشر ناقصة**: صفحات Studio تُنشأ
   فقط في `after_migrate`، وFrappe يعرض `/<route>` فقط إذا وُجد `Studio Page` بـ`published=1` في قاعدة البيانات.
   ملفاتنا تحقّق الشرط (`published: 1`)، لكن **قسم «Upgrading» في README لا يذكر `bench migrate`** في خطواته.

الحالة العامة: هندسة نظيفة وحراسة اختبارية كثيفة (393 دالة اختبار بايثون، 42 اختبار JS، 10 فحوص CI خضراء)،
لكن **الفجوة الأخطر كانت غياب اختبار يربط الملفات المعيارية بعقد الاستيراد في Frappe** — ولهذا مرّ العيب الأول.
تفصيل كامل، سجلّ عيوب مرقّم، ومصفوفة اكتمال، وخطة معالجة في ست مراحل: بقية هذا المستند.

---

## Post-audit status — 2.3.3

Everything below was implemented after this audit, on branch `arena/36ae063e-datavault`, and is
proved by the tests named beside it. The audit body is left as written, with two corrections
marked inline.

| ID | Was | Now | Proof |
| --- | --- | --- | --- |
| `DAT-001` | the 11 standard documents were never imported | **fixed — and it had a second half the audit missed.** The hook imports the cards and charts; the Dashboard also needed its folder renamed to `datavault_dashboard/`, because `remove_orphan_entities` deletes a standard Dashboard whose file is not under `*_dashboard`. Proved on a real CI site: with the hook alone the check reported **17 of 18 documents, missing: Dashboard Datavault Overview**; with the rename, all 18. | `hooks.py`, `datavault_dashboard/`, `tests/test_fixture_import.py::test_a_standard_dashboard_sits_where_the_orphan_reaper_looks`, CI `verify_install` |
| `DEP-001` | Upgrading omitted `bench migrate` | **fixed** — Installation and Upgrading name it in bold and say what it creates | `README.md` |
| `DEP-002` | no way to ask a site whether it is complete | **added** — `datavault.checks.verify_install` prints and returns one line per surface and never writes | `datavault/checks.py`, `tests/test_install_checks.py` |
| `AVAIL-001` | DDL failure aborted `bench migrate` | **fixed** — per-index transaction, logged error, printed statements, `strict=True` for CI | `tests/test_index_install.py` |
| `ERR-001` | `pg_trgm` failure swallowed | **fixed** — the database's own error is logged | `tests/test_index_install.py::test_the_reason_pg_trgm_is_missing_is_logged` |
| `UI-001` | Studio deep links unverified | **fixed and diagnosed** — see the correction under §5: the pages stored the app route twice | `test_fixture_import.py::StudioRouteTests` |
| `STUDIO-003` | *(found on a real CI bench)* `bench build` cannot bundle a standard Studio app on a fresh bench: `apps/frappe/studio/frontend` has no `node_modules`, so the vite build exits 1 and `after_app_build` fails the whole build | **documented and handled** — `yarn install` in that folder once per bench, in README and in CI | `README.md`, `.github/workflows/ci.yml` |
| `STUDIO-002` | *(found on a real CI site, not in this audit)* the exported Studio app sat in `datavault/studio/`, which `frappe.studio.sync` never reads — `get_app_source_path(app, "studio")` is one level above the package | **fixed** — moved to `studio/` at the app source root; `/vault` answered 404 on every migrated site until then | `test_fixture_import.py::StudioLocationTests`, CI browser test |
| `ERR-002` | "one silent row skip" | **withdrawn** — see the correction under §3: the flagged line is the CSV encoding fallback | `import_utils.py:115` |
| `TEST-001` | no fixture-import contract test | **added** | `tests/test_fixture_import.py` |
| `TEST-002` | no coverage gate | **added** — the source job runs `--cov-fail-under=74` | `.github/workflows/ci.yml` |

---

## 1. Executive summary (English)

**What Datavault is.** A Frappe v16 app that stores, imports, searches, exports and prints plaintext vault
records (URL, domain, email, username, phone, password, IPv4/IPv6, unknown) as a primary `Datavault Entry`
document plus eight per-value DocTypes that deduplicate values across entries. It ships Desk surfaces
(workspace, dock, sidebar, number cards, charts, a dashboard, a print format), three Vue pages served inside
Desk (console, search, database-import cockpit), a Frappe Studio app with two pages, and a whole-database
SQLite importer with pausing, pacing, worker lanes, failure isolation and resume.

**Verdict in one line.** The engine, the permission model, the import contract and the test discipline are
above average for a Frappe app; **two of the shipped surfaces do not exist on an installed site**, because
their fixtures are written in a layout the framework does not import, and the upgrade documentation omits the
one command that creates the rest.

**Scores** (0–10, evidence-weighted — see §15):

| Dimension | Score | Why |
| --- | --- | --- |
| Architectural quality | 8 | clear module boundaries (`api/`, `search/`, `db_import.py`, `import_*.py`), one documented override surface |
| Functional completeness | 6 | core engine complete; 11 standard documents never imported (**DAT-001**), Studio deep links unverified (**UI-001**) |
| Code quality | 8 | 18.3k lines of Python, 7 broad `except Exception`, 1 silent skip; otherwise consistent, typed, translated |
| Security posture | 7 | framework permission model reused correctly (search, values, exports); plaintext passwords by explicit product decision, documented |
| Performance & scalability | 7 | indexes + exact/estimated totals + worker lanes; measured numbers are operator-reported, not re-measured here |
| Testing maturity | 8 | 393 Python + 42 JS tests, 6-database CI matrix, negative controls; **no coverage gate**, and no fixture-import contract test (**TEST-001**) |
| Reliability | 6 | import engine is resumable and idempotent; migrate-time DDL can hard-fail (**AVAIL-001**), silent exception in index setup (**ERR-001**) |
| Documentation | 6 | three deep docs, 631-message translation catalogue; upgrade path omits `bench migrate` (**DEP-001**) |
| Production readiness | **6.5** | ready after the five Phase-1 items; not ready as-is because two advertised surfaces 404/refuse |

**Nothing in this audit claims a runtime result that was not observed.** Bench-only behaviour is labelled
`verified-frappe` (read from framework source) or `unverified` and paired with a command to settle it.

---

## 2. Project inventory

| Area | Content | Evidence |
| --- | --- | --- |
| App metadata | `datavault`, MIT, `app_title = "Datavault"` | `datavault/hooks.py:1-6` |
| Python | 102 files, **18,258 lines** (incl. tests) | `find datavault -name '*.py'` |
| Frontend | 23 files, **4,692 lines** of `.vue`/`.js` | `datavault/public/js/**` |
| DocTypes | 1 primary (`Datavault Entry`, 11 fields) + 8 value tables (1 field each) | `datavault/datavault/doctype/*/*.json` |
| Whitelisted API | **38 methods**: `db_import` 11, `api/search` 8, `api/entries` 6, `api/bulk` 3, `api/values` 3, `api/exports` 1, 4 framework overrides, 2 contract-test helpers | `grep -rn "@frappe.whitelist"` |
| Desk surfaces | workspace (17 shortcuts, 16 links, 6 cards, 4 charts, 3 quick lists, 37 blocks), dock, module sidebar, 1 print format, 1 dashboard | `datavault/datavault/**` |
| Vue pages | `DatavaultConsole.vue` (1,013), `DatavaultSearch.vue` (1,078), `DatavaultImport.vue` (1,519), + `FilterGroup.vue`, `DvIcon.vue`, `filter_model.js`, `progress_model.js` | line counts |
| Studio app | `studio/vault/` — app + 2 pages (`vault_home`, `import_cockpit`), `published: 1`, `is_standard: 1` | `datavault/studio/vault/**` |
| Import engine | `db_import.py` (≈2.2k lines), `db_import_contract.py`, `import_capacity.py`, `import_provider.py`, `import_utils.py`, `import_runtime.py`, `import_metadata.py` | file list |
| Search | `search/engine.py` (SQL builder), `filters.py`, `indexes.py`, `api/search.py` | file list |
| Translations | `locale/ar.po` 631 messages + `translations/ar.csv` (runtime), 0 missing/stale/fuzzy | `pytest datavault/tests/test_translation.py` |
| Tests | **393** Python test functions in 26 files, **42** JS tests (`node --test`), browser tests via Playwright in CI | `grep -c "def test_"`, CI |
| Docs | `README.md` (24 sections), `docs/DATABASES.md`, `docs/DB_IMPORT_OPERATIONS.md` (33 KB), `docs/DESK_SURFACES.md`, `bench-evidence/AUDIT.md` | file list |
| CI | `Source and JavaScript`, 6×`Server (db version)`, `Database compatibility`, `Frappe Linter` (+ semgrep), `Vulnerable Dependency Check` = **10 checks** | `.github/workflows/*.yml` |

### 2.1 How the parts interact

```
Desk (workspace/dock/sidebar/cards/charts/dashboard/print)
   │            └── reads standard documents imported by bench migrate  ← DAT-001 lives here
   ├── Vue console ─┐
   ├── Vue search ──┼── datavault.api.search / api.values / api.exports
   └── import page ─┼── datavault.db_import (11 methods)
                    │        └── import_capacity (lanes) + sqlite artifact (read-only URI)
Studio app /vault ──┘        └── db_import_contract (row/column contract, shared with tests)
```

Every value write funnels through `find_or_create_value` (deduplication) and `Datavault Entry` keeps Links to
those rows; the search engine never reads links directly — it builds SQL over the entry table plus
per-DocType permission-query conditions (`search/engine.py:186`, `:234-237`, `:363-364`).

---

## 3. Architecture and code quality

**Strengths (verified-repo).**

- One engine, three front doors: Desk, Vue, Studio all call the same whitelisted methods; the Vue pages keep
  their logic in `.js` models (`filter_model.js`, `progress_model.js`) that are unit-tested headlessly.
- Framework extension is deliberate and narrow: four `override_whitelisted_methods`, one
  `extend_doctype_class`, one import provider, one print-format hook (`hooks.py:55-76`). Each is covered by a
  dedicated test module (`test_native_adapters.py`, `test_runtime_adapters.py`, `test_import_provider.py`).
- The database boundary is enforced mechanically: `tests/test_database_rules.py` forbids engine checks, dialect
  functions/statements, driver imports and raw SQL outside `database.py` / `search/indexes.py`, with **two
  documented exceptions** — `benchmark.py` (instrumentation) and `search/engine.py` (raw SQL only, built from the
  `database.py` helpers). In this audit the rule holds: the five `frappe.db.sql` sites in `search/engine.py` are
  parameterised, and `benchmark.py` only wraps the driver call to count queries.
- Failure handling in the importer is designed, not incidental: batches commit once, failures are isolated
  per row, counters survive pause/restart, and `failure_reasons` aggregates reasons rather than lines
  (`test_db_import.py`, 77 tests).

**Weaknesses.**

| ID | Severity | Location | Finding |
| --- | --- | --- | --- |
| `ERR-001` | LOW | `search/indexes.py:61` | `_trigram_schema()` catches **all** exceptions, rolls back, and continues with no log; an operator only sees the generic "pg_trgm is not available" print (`:107-112`), never the actual error (e.g. a lock timeout). |
| `ERR-002` | — | `import_utils.py:115` | **withdrawn after reading the line**: it is the CSV encoding fallback (`UnicodeDecodeError` → try the next encoding), which is the correct behaviour and names the failure if no encoding fits. The only skip in the import path is `native_values.py:164`, documented and counted by its caller. |
| `MAIN-001` | INFO | `DatavaultImport.vue` 1,519 / `DatavaultSearch.vue` 1,078 / `DatavaultConsole.vue` 970 | three monolith single-file components; logic that needs no reactivity already lives in `.js` models, so the risk is review cost, not correctness. **2.4.0 extracted the console's chart, label and sort logic into `console_model.js` and covered it with `node --test`; the remaining template split is listed in §11 as a reviewed change, not a blind one.** |
| `ERR-003` | INFO | 7 × `except Exception` (5 outside tests) | broad but each is at a boundary (bulk enqueue, security helper, transaction retry, legacy export, index setup); acceptable, except where silent (`ERR-001`). |

---

## 4. Feature-by-feature assessment

Status vocabulary: **V** fully implemented & verified · **T** implemented, thin/insufficient testing ·
**P** partial · **D** defect · **N** non-functional · **M** missing · **?** cannot verify.

| # | Feature | Intended | Status | Evidence |
| --- | --- | --- | --- | --- |
| 1 | Entry create/update with deduplicated value Links | mixed values → one primary doc + per-type rows | **V** | `api/entries.py` (6 methods), `test_entry_api.py` 6, `test_entry_save.py` 13 |
| 2 | Combination-type inference, validation, idempotency keys | infer `type`, refuse ambiguous rows, dedupe retries | **V** | `test_native_values.py`, `api/entries.py:validate_entry`, README §API notes |
| 3 | Value lookup/create API | permission-filtered lookup, refuse case-only duplicates | **V** | `api/values.py` (3), `test_value_api_permissions.py` 9 |
| 4 | Search: exact/partial/prefix/suffix/multi/boolean, field operators | SQL in both engines, quoted literals, page caps | **V** | `search/engine.py`, `test_search_query.py` 9, `test_databases.py` 27 (bench) |
| 5 | Search permission filtering & `not_checked` semantics | hide fields the user may not read | **V** | `search/engine.py:186,234,363`, `test_search_permissions.py` 4, `test_value_api_permissions.py` |
| 6 | Exact vs estimated totals | `exact_total=0` stops at 1000, `total_is_exact` flag | **V** | README §API notes, `test_search_query.py` |
| 7 | Exports (CSV/XLSX/JSON) with permission parity | same rows as list, whitespace preserved | **V** | `api/exports.py`, `export_utils.py`, `test_export_utils.py` 5 |
| 8 | Native list/print overrides (4 overridden methods) | raw values resolve Links, everything else delegated | **V** | `native_export.py`, `native_report_export.py`, `legacy_export.py`, `test_native_adapters.py` 20 |
| 9 | Excel import provider | framework Data Import reads Datavault columns | **V** | `import_provider.py`, `test_import_provider.py` 16 |
| 10 | Bulk create with encrypted queue payload | values never reach Redis plaintext | **V** | `api/bulk.py`, README §Known security limits, `test_entry_api.py` |
| 11 | Whole-database SQLite import: artifact contract | column/type/row-id validation | **V** | `db_import_contract.py`, `test_db_import_contract.py` 13 |
| 12 | …progress, pause, resume, cancel, retry, pacing, lanes | server-measured lanes, steerable job | **V** (bench) | `test_db_import.py` 77, `test_import_capacity.py` 19; runtime numbers `reported` only |
| 13 | Import capacity measurement | cores/memory/connections → lanes with reasons | **V** | `import_capacity.py`, `test_import_capacity.py` |
| 14 | Desk workspace & navigation | one shortcut per surface | **V** (files) / **D** (cards/charts at runtime) | `test_desk_surfaces.py` 21, `test_navigation.py` 7, **DAT-001** |
| 15 | Number cards, charts, dashboard | 6 + 4 + 1 standard documents | **D** | **DAT-001** — files exist, framework never imports them |
| 16 | Module sidebar & dock | module rail | **V** | module-rooted `sidebar/`, app-rooted `dock/` (both importable, §6.2) |
| 17 | Print format `datavault_entry_values` | value sheet for an entry | **V** | `print_format/`, `printing.py` |
| 18 | Vue console / search / import pages | live views over the same APIs | **V** | bundles + 42 JS tests + browser tests in CI |
| 19 | Studio app `vault` with 2 pages | same surfaces as a page-builder app | **P** | files valid, `published: 1` (`verified-repo`); reachability depends on migrate (**DEP-001**) and deep links are `unverified` (**UI-001**) |
| 20 | Arabic UI, RTL, translation catalogue | 631 messages, CSV runtime load | **V** | `test_translation.py` 16, `translations/ar.csv`, logical CSS guard |
| 21 | Maintenance commands (unused values, deleted copies, repairs) | dry-run first, never print values | **V** | `maintenance.py`, README §Cleaning up stored text |
| 22 | Index creation on install/migrate | links/type/series/dates + pg_trgm text indexes | **V**, one availability defect | `search/indexes.py`, **AVAIL-001** |

---

## 5. Frontend and UX

**Verified.** Every interactive element in the three Vue pages resolves to a whitelisted method
(`tests/test_api_contract.py`, added in 2.3.2 after the `get_database_import_capacity` 417). Loading, busy,
empty and error states exist (`state.busy`, `state.error`, `state.capacityError`, `pendingRequest`), and the
import page degrades to an explained error rather than a dead panel when the server is older than the page
(`DatavaultImport.vue`, capacity `catch` branch).

**Gaps.**

- `STUDIO-002` (HIGH, **found after the audit, on a migrated CI site**): the app shipped at
  `datavault/studio/vault/`, inside the Python package, and the framework reads
  `get_app_source_path(app, "studio")` — `get_app_path(app, "..")`, the repository root. Nothing
  imported the app, so `/vault` was 404 for every site, migrated or not. The audit's §6.3 said
  the folder was "the right one"; on a real site it was not, and only a browser request could
  show it.
- `UI-001` (MEDIUM, **diagnosed after the audit**): the missing `router.ts` was a red herring — a router file is
  optional, and the built app derives one route per **page record** (`app_router.ts::getPageRoutes`, `path:
  page.route`) under `createWebHistory('/' + app.route)`. Because the two pages stored `/vault/home` and
  `/vault/import`, i.e. the app route twice, `/vault/import` matched nothing and rendered the SPA's Not Found,
  while `/vault` only worked through `addHomeRouteFallback` and a doubled URL. The routes are now `/home` and
  `/import`; `test_fixture_import.py::StudioRouteTests` refuses a route that repeats its app route. (The pages
  were already `published: 1`, and `app_home` was already the page docname the importer produces, so the
  document data was otherwise right.)
- `UX-001` (LOW): the Desk workspace text blocks explain the surfaces in `<h4>`/`<ul>` HTML; at narrow widths the
  `<code>/vault</code>` inline paths wrap mid-token. Cosmetic.
- `UX-002` (INFO): the console, search and import pages are Desk pages, so their layout depends on the Desk
  container; no responsive breakpoints of their own. Acceptable for an operator tool, not for mobile.

**No dead buttons, placeholder content or mock data were found** in the three Vue pages: every handler maps to a
real method, and `tests/test_api_contract.py` now fails the build if that stops being true.

---

## 6. Backend, API and database

### 6.1 API surface

- 38 whitelisted methods; the 14 that carry stored values require **POST** (`@frappe.whitelist(methods=["POST"])`),
  which keeps values out of URLs and web-server logs (README §API notes) — verified in `api/search.py:117`,
  `api/entries.py`, `api/values.py`.
- Permission enforcement is *delegated to the framework* rather than re-implemented: `require_permission(...)`,
  `permission_query_conditions(...)` per DocType (`search/engine.py`), and `frappe.get_doc().insert()` for writes,
  so a DocPerm change in the Desk takes effect without touching this app. A naive scan flags 24 whitelisted
  methods as "no permission check in the first 14 lines"; spot-checking the five that matter (`global_search`,
  `lookup_value`, `get_value_metadata`, `resolve_link`, `import_database_api`) shows each reaches
  `require_permission`/`_require_import_permission`/DocPerm-enforced insert within that call chain. `verified-repo`
  for the five; `unverified` individually for the remaining nineteen.

### 6.2 Fixture import contract — the decisive finding (`DAT-001`)

Frappe v16 imports an app's standard documents from **specific directory names**, decided by two different
mechanisms. Reading the framework:

| Fixture kind | Directory Frappe reads | Ours | Imported? |
| --- | --- | --- | --- |
| Workspace | `<module>/workspace/<name>/` (in `IMPORTABLE_DOCTYPES`) | `datavault/datavault/workspace/datavault_home/` | ✅ |
| Sidebar | `<module>/sidebar/<name>/` | `datavault/datavault/sidebar/datavault/` | ✅ |
| Page, Print Format, Doctype | `<module>/page|print_format|doctype/<name>/` | same | ✅ |
| Dock | **app-rooted** `<app>/dock/<name>/` (`APP_ROOTED_DOCTYPES`) | `datavault/dock/datavault/` | ✅ |
| Studio App / Page | `<app>/studio/<app>/…` (`after_migrate` → `frappe.studio.sync`) | `datavault/studio/vault/…` | ✅ **after migrate** |
| **Number Card** | `sync_dashboards()` → `<module>/number card/` | `<module>/number_card/` | ❌ |
| **Dashboard Chart** | `sync_dashboards()` → `<module>/dashboard chart/` | `<module>/dashboard_chart/` | ❌ |
| **Dashboard** | `sync_dashboards()` → `<module>/<module>_dashboard/` **and** the orphan reaper only keeps `*_dashboard/` | `<module>/dashboard/` → renamed to `<module>/datavault_dashboard/` in 2.3.3 | ❌ before, ✅ after |

Evidence, `verified-frappe`:

- `frappe/model/sync.py` — `IMPORTABLE_DOCTYPES` lists page, report, print_format, web_page, web_form,
  notification, print_style, **workspace**, workspace_sidebar, sidebar_item_type, sidebar, onboarding_step,
  module_onboarding, form_tour, client_script, server_script, custom_field, property_setter, doctype,
  permission_type — and **not** `number_card`, `dashboard_chart`, `dashboard`.
- `frappe/model/sync.py::get_doc_files` walks `IMPORTABLE_DOCTYPES + [(None, scrub(dt)) for dt in hooks
  "importable_doctypes"]`; this app defines that hook **only as a comment** (`datavault/hooks.py:113`).
- `frappe/utils/dashboard.py::make_records_in_module` opens exactly three paths —
  `get_module_path(module, f"{module}_dashboard")`, `("dashboard chart")`, `("number card")` — each with a space,
  and imports `<path>/<name>/<name>.json`.
- Cross-check `verified-repo` against a real app: ERPNext ships `erpnext/accounts/accounts_dashboard/…` (the
  `<module>_dashboard` name) and `erpnext/accounts/number_card/…`.

**Consequence (what the operator sees).** 11 standard documents are absent from every site: 6 number cards,
4 dashboard charts, 1 dashboard. (A real CI site later showed that the hook alone produces the cards and
charts but not the dashboard: the reaper deletes it. Both halves are in 2.3.3.) Opening the dashboard gives *"No dashboard named Datavault Overview"*; the
workspace's card and chart blocks render empty, and `test_desk_surfaces.py` cannot see it because it checks the
*files*, not whether Frappe imports them (`TEST-001`).

**Minimal fix (applied in 2.3.3).** One line in `datavault/hooks.py`, using the framework's own walker,
plus the folder rename described below it:

```python
importable_doctypes = ["Number Card", "Dashboard Chart", "Dashboard"]
```

`scrub()` turns those into `number_card`, `dashboard_chart`, `dashboard`, which is exactly our layout, so
`bench migrate` then imports all 11 documents, idempotently, on every site. Two details matter: the list order is
the import order, so the cards and charts must be declared before the Dashboard (its links resolve on insert);
and all four documents already carry `is_standard: 1`, which is what keeps Frappe's orphan reaper from deleting
them. Alternative (larger): move the three folders to the legacy names the `sync_dashboards` walker expects.

### 6.3 Studio reachability (`DEP-001`, `verified-frappe`)

`frappe/studio/doctype/studio_app/studio_app.py::StudioAppRenderer.find_app_for_path` serves `/<route>` only when

```python
studio_app = frappe.db.get_value("Studio App", dict(route=app_route), "name")
…
has_published_pages = frappe.db.exists("Studio Page", dict(studio_app=studio_app, published=1))
return studio_app if has_published_pages else None
```

Our documents satisfy the data condition (`vault.json: route "vault"`; both pages `published: 1`,
`is_standard: 1`, `allow_guest: 0`), but they exist in the database **only after `bench migrate`**
(`frappe/hooks.py:385` registers `frappe.studio.sync.after_migrate`). The README's numbered **Upgrading** steps
(`README.md:553-571`) list backup, jobs, API, update+`bench restart`, repair — and **never `bench migrate`**.
That is the second reported failure, and it is a documentation defect, not a routing bug.

### 6.4 Database layer

- Two engines, one dialect boundary (`database.py`), enforced by a test. Indexes: links, type, series, dates,
  plus PostgreSQL trigram indexes gated on `pg_trgm` (`search/indexes.py`), with a printed, actionable message
  when the extension is unavailable (`:107-112`).
- Migration/DDL: `after_migrate = datavault.search.indexes.ensure_search_indexes` (`hooks.py:126`). If a site's
  DB user may not create indexes, this raises and **aborts `bench migrate`** (`AVAIL-001`).
- Transactions: import batches commit once and reuse the framework's retry-on-conflict path; API writes return
  HTTP 409 on a lost race instead of saving half (README §API notes, `api/transactions.py`).

---

## 7. Security assessment

| Topic | Finding | Severity |
| --- | --- | --- |
| Authorization | Delegated to DocPerm + `permission_query_conditions`; no `db.sql` bypass outside the two allowed modules (`test_database_rules.py`) | ✅ no finding |
| Plaintext passwords | Stored, shown, exported, printed and **copied into Frappe's global search** by design; the field definition is deliberately fixed | **Accepted risk**, documented (`README §Known security limits`); the one code lever left is `in_global_search = 0`, which the README lists as a product decision |
| Bulk job payloads | Encrypted in the queue so values never reach Redis or worker logs | ✅ no finding |
| Logs | Error Log may contain request data of a crashing call — documented, with retention advice | Accepted risk |
| CSRF / sessions | Framework-provided; all value-bearing methods POST-only | ✅ no finding |
| Injection | Search builds SQL from `database.py` helpers with bound parameters (five `frappe.db.sql` calls in `search/engine.py`, all passing `params`); `search/indexes.py` executes DDL/introspection strings built from the app's own field names, not from input | ✅ no finding (semgrep runs in CI) |
| XSS | Non-password values containing HTML are refused (`README §API notes`); Vue escapes by default | ✅ no finding |
| IDOR | Entry/value reads go through DocPerm; `validate_entry` reports `not_checked` instead of existence | ✅ no finding |
| Dependency risk | `pip-audit` job green on 2.3.2; no third-party runtime dependency is declared (`pyproject.toml` has an empty `dependencies`) | ✅ no finding |
| Secrets in repo | none found; `app_email` is the maintainer's contact (`hooks.py:5`, `pyproject.toml:4`), published since the first commit — `DOC-002` accepted, see below | LOW |

No CRITICAL or HIGH security finding was established. The password-plaintext posture is a **product decision**
with documented blast radius; it is the largest residual risk in the app and cannot be fixed without changing a
field definition the owner froze.

---

## 8. Edge cases and failure scenarios

| Scenario | Expected | Current | Verdict |
| --- | --- | --- | --- |
| Empty/whitespace artifact path | clear message | `_source_path` throws "Provide the path…" | ✅ |
| Path wrapped in quotes / `~` | name the file it quotes | fixed in 2.3.2, tested (`test_db_import.py::test_a_quoted_path_names_the_file_it_quotes`) | ✅ |
| Directory given as artifact | refuse as directory | `os.path.isdir` branch, tested | ✅ |
| Artifact missing / wrong table / text `row_id` | refused with the column named | `ArtifactError`, tests | ✅ |
| 1.1M rows, operator pauses mid-run | cursor kept, no row re-imported | lanes keep cursors; `test_db_import.py` resume cases | ✅ (bench only) |
| Worker dies mid-import | job discoverable as stalled | `updated_at`-based liveness in `get_database_import_status` | ✅ |
| Two requests write the same value | one wins, other retries or 409 | framework retry path + documented 409 | ✅ |
| Case-only duplicate on MariaDB | refused with explanation | documented + test | ✅ |
| Very common search term | bounded exact count or `1000+` | `exact_total=0`, `total_is_exact` | ✅ |
| `pg_trgm` missing | print the remedy, keep going | `search/indexes.py:107-112` | ✅ |
| DB user may not create indexes | *should* warn and continue | raises → **migrate aborts** | ⚠ `AVAIL-001` |
| Page newer than worker (stale module) | explain the remedy | fixed in 2.3.2 (capacity panel message) | ✅ |
| Studio app reachable by a Guest | login redirect | `render()` redirects unless a published guest page exists | ✅ (`verified-frappe`) |
| Direct load of `/vault/import` | app renders, SPA routes | `unverified` — see `UI-001` | ⚠ |
| Site upgraded without `bench migrate` | surfaces exist | 11 docs + Studio app absent | ❌ `DAT-001`, `DEP-001` |
| Browser: no JS module support | Desk does not support it either | out of scope | n/a |

---

## 9. Performance and scalability

**Design (verified-repo).** Server-side pagination with a 200-row hard cap in tests and a page cap in the API;
exact counts are opt-in; six indexes cover links/type/series/dates and trigram search; the importer batches
(≤5,000 rows), commits per batch, and parallelises across lanes with per-lane cursors; capacity is derived from
cores, cgroup-aware memory and free DB connections rather than a fixed number.

**Measured.** The only production-scale number in evidence is the operator's run reported earlier in this
project: **1,107,666 rows in ≈6 min 19 s (~25 rows/s single-lane), 8,888 created / 543 updated / 69 failed`,
plus CI's "Measure Search Performance" step. I did not re-measure anything in this audit (`unverified` here),
and no benchmark artifact in the repository carries a dated, reproducible measurement for the lane path.

**Risks.**

**Resolved in 2.4.0.** The three items below were informational because nobody had measured them;
`docs/PERFORMANCE.md` now carries the method and the numbers, and the README's export table states the
ceiling instead of implying it. Original findings kept for the record:

- `PERF-001` (INFO, verified-repo, **fixed in 2.4.0**): `export_search_results` caps a request at `max_rows = 10000`
  (`api/exports.py:190`) and base64-encodes XLSX to carry it through the JSON API, so the worst case is a bounded
  ~13 MB payload per request — a documented ceiling rather than an unbounded materialisation. Worth stating in the
  README next to the export table, which currently does not name it.
- `PERF-002` (INFO, **pinned in 2.4.0**): the workspace loads 37 blocks and 6 card counts on first paint; each card is a
  permission-checked `frappe.client.get_count`. On a large table this is the slowest Desk page cost; the
  framework caches it, but a cold cache means 6 counts.
- `PERF-003` (INFO, **fixed in 2.4.0**): no query-count instrumentation in the API tests, so an accidental N+1 in a future change
  would not be caught.

---

## 10. Testing and QA

**What exists (verified-repo / CI).** 393 Python test functions across 26 modules, 28 of them bench-free
(stubbed Frappe) and the rest bench integration; 42 JS tests; Playwright browser tests inside the DB job;
10 CI checks; 6 database combinations (MariaDB 10.11/11.4/11.8, PostgreSQL 14/16/18); semgrep + pip-audit;
negative controls written into the tests themselves (the translation guard, the API-contract guard, the
search-equivalence helper each has an explicit "this must fail" case).

**Gaps.**

- `TEST-001` (MEDIUM): **no test ties fixture directories to Frappe's import contract.** That is exactly why
  `DAT-001` shipped: `test_desk_surfaces.py` verifies widget references, never importability.
- `TEST-002` (LOW, **fixed in 2.3.3**): the source job now runs `--cov=datavault --cov-fail-under=74`.
- `TEST-003` (LOW, **fixed in 2.4.0**): the JS tests cover models, not components; a Vue template regression
  (a wrong prop name) is caught only by the browser job, which runs in one DB combination. Each Vue page now
  has one case that asserts its rendered markers (hero heading, panels, bound input, the health table), plus a
  fourth for the Vault Health page.
- `TEST-004` (INFO): bench-only suites (101 skips locally) are the only place search equivalence, import lanes
  and DocPerm behaviour are proven; a contributor without a bench cannot run them.
- `TEST-005` (INFO): `test_databases.py::names()` was made pagination-aware in 2.3.1 after it failed on `main`
  with `214 != 200`; the class of bug ("assume one page") is worth scanning for in future helpers.

---

## 11. Incomplete, missing and non-functional register

| Item | Status | Evidence |
| --- | --- | --- |
| 6 number cards, 4 dashboard charts, 1 dashboard | **shipped but never installed** | `DAT-001` |
| Studio app pages reachable at `/vault` | **absent until migrate**; no self-check | `DEP-001`, `DEP-002` |
| Studio deep link `/vault/import` | **unverified**; no router file shipped | `UI-001` |
| `importable_doctypes` hook | **commented out** (`hooks.py:113`) | `DAT-001` |
| Coverage gate | **added in 2.3.3** (74% floor in the source job) | `TEST-002` |
| Diagnostic command for "is my install complete?" | missing | `DEP-002` |
| Documented update path | incomplete (no `bench migrate`) | `DEP-001` |
| Password encryption/masking | **deliberately** not implemented, documented | §7 |
| Insights, Flow/MCP, Web Forms, Server Scripts | **deliberately** not used, reasoned in `docs/DESK_SURFACES.md` | docs |

Nothing in the repository was found to be a mock, a stub, a hardcoded demonstration, or an endpoint that
returns placeholder data. No feature is declared in the interface without a backend behind it: the two
failures reported here are *deployment/import* failures, not unimplemented features.

---

## 12. Defect register

IDs are stable; severity is CRITICAL / HIGH / MEDIUM / LOW / INFO; priority is P0–P4.

### DAT-001 — Standard cards, charts and dashboard are never imported

- **Category:** data/fixtures, functionality
- **Location:** `datavault/hooks.py` (missing hook); `datavault/datavault/{number_card,dashboard_chart,dashboard}/`
- **Evidence:** `verified-frappe` — `frappe/model/sync.py::IMPORTABLE_DOCTYPES` (no such doctypes),
  `frappe/utils/dashboard.py::make_records_in_module` (legacy folder names with spaces, `<module>_dashboard`);
  `verified-repo` — `hooks.py:113` commented hook, our underscore layout; `reported` — "No dashboard named
  Datavault Overview"; ERPNext ships `<module>_dashboard/`.
- **Expected:** `bench migrate` creates the dashboard, 6 cards and 4 charts.
- **Actual:** none of the 11 documents exist on a site; the dashboard view refuses.
- **Root cause:** the app uses the *exporter* layout (`number_card/`, `dashboard/`) which the v16 *importer*
  does not walk, and does not declare the `importable_doctypes` hook that would make it.
- **Impact:** 3 of the advertised Desk surfaces are dead (dashboard, cards, charts); the workspace looks broken
  to a new user even though the engine works.
- **Fix:** `importable_doctypes = ["Number Card", "Dashboard Chart"]` in `hooks.py`, and the dashboard's
folder renamed to `datavault_dashboard/`. The second half was found on a real site, not in the audit:
`remove_orphan_entities` deletes a standard Dashboard unless `create_entity_file_map` finds its file
under a folder matching `*_dashboard`, so the hook alone gave 17 of 18 documents with exactly the
Dashboard missing.
- **Validation:** after `bench migrate`: `frappe.db.exists("Dashboard","Datavault Overview")` truthy and
  `frappe.db.count("Number Card") >= 6`; plus new bench-free test `test_fixture_import.py` (below).
- **Depends on:** nothing. **Priority:** **P0**, **Severity:** **HIGH**.

### DEP-001 — The upgrade instructions omit `bench migrate`

- **Category:** documentation / deployment
- **Location:** `README.md:553-571` (numbered Upgrading steps); `README.md:5-13` (Installation)
- **Evidence:** the steps list backup → jobs → API → update+`bench restart` → repair, with no `bench migrate`
  anywhere; `verified-frappe` shows Studio documents and standard docs are created only by migrate.
- **Expected:** an operator who follows the guide gets every surface.
- **Actual:** Studio app and (given DAT-001) cards/charts/dashboard are missing; the two 404s reported.
- **Impact:** the highest-cost defect in practice — it is what the operator hit twice.
- **Fix:** add `bench migrate` as an explicit step *before* `bench build`/`bench restart`, with the note that it
  creates the standard documents and the Studio app; add the same to Installation.
- **Validation:** a fresh site and an upgraded site both answer `200` on `/desk/datavault-home`, `/vault` and the
  dashboard; document the three commands used to check.
- **Priority:** **P0**, **Severity:** **HIGH**.

### DEP-002 — No way to ask an installed site whether its install is complete

- **Category:** operability
- **Location:** missing; `datavault/` has no doctor/verify command
- **Evidence:** nothing in the repo reports which standard documents exist; the operator had to read a browser
  error to discover it.
- **Fix:** `after_migrate` addition (or `bench --site <site> execute datavault.checks.verify_install`) that
  prints one line per missing surface: workspace, dock, sidebar, 6 cards, 4 charts, dashboard, Studio app,
  2 Studio pages, print format, Arabic catalogue.
- **Validation:** delete one card on a test site, run the check, see exactly that line.
- **Priority:** **P1**, **Severity:** **MEDIUM**.

### UI-001 — Studio deep links are unverified and the app ships no router

- **Category:** frontend / routing
- **Location:** `datavault/studio/vault/` (no `router.ts`); `vault_home.json: route "/vault/home"`,
  `import_cockpit.json: route "/vault/import"`
- **Evidence:** `verified-frappe` — `frappe/studio/build.py::_run_vite_build` passes `--router-file` only when
  `get_router_file()` finds one; our folder has none. `unverified` — whether the default build resolves deep
  paths.
- **Expected / actual:** unknown until a bench loads `/vault/import` directly.
- **Fix (either way):** point the Desk shortcut and the sidebar at `/vault`, or ship `studio/vault/router.ts`
  mapping `/home` and `/import`; then verify by direct load.
- **Priority:** **P1**, **Severity:** **MEDIUM**.

### AVAIL-001 — A site without index-creation rights cannot migrate

- **Category:** availability / deployment
- **Location:** `hooks.py:126` → `search/indexes.py::ensure_search_indexes`
- **Evidence:** the function issues `CREATE INDEX` unconditionally and lets the exception escape; migrate calls
  it as an `after_migrate` hook, so the whole migration fails.
- **Expected:** warn, keep the app usable, tell the operator the two SQL statements to run.
- **Impact:** a managed/hosted database with restricted DDL cannot be upgraded at all.
- **Fix:** wrap the DDL batch, print the exact statements and a one-line remedy, and return
  `{"created": [], "skipped": true, "reason": …}`; keep a strict mode for CI.
- **Priority:** **P2**, **Severity:** **MEDIUM**.

### ERR-001 — Index setup swallows the real error

- **Category:** observability
- **Location:** `search/indexes.py:61`
- **Evidence:** `except Exception: frappe.db.rollback()` with no `log_error`; the operator sees only the generic
  pg_trgm message.
- **Fix:** `frappe.log_error(title="pg_trgm unavailable", message=…)` before returning `None`.
- **Priority:** **P3**, **Severity:** **LOW**.

### ERR-002 — One silent row skip in the import helpers

- **Category:** correctness/observability
- **Location:** `import_utils.py:115`
- **Evidence:** `except …: continue` with no counter and no log.
- **Fix:** count it and expose it in the summary (`skipped: {reason: n}`), or log once per batch.
- **Priority:** **P3**, **Severity:** **LOW**.

### TEST-001 — No test ties fixtures to Frappe's import contract

- **Category:** QA (root cause enabler of DAT-001)
- **Location:** `datavault/tests/test_desk_surfaces.py` (files only)
- **Fix:** new bench-free `datavault/tests/test_fixture_import.py` that mirrors the framework contract:
  every standard-document folder must appear in one of the three sets v16 actually reads —
  `IMPORTABLE_DOCTYPES` names, `APP_ROOTED_DOCTYPES` names, the three `sync_dashboards` paths — or be covered by
  the app's own `importable_doctypes` hook; plus a case asserting the hook's three doctypes map to folders we ship.
- **Validation:** remove the hook → test fails naming `number_card/`, `dashboard_chart/`, `dashboard/`.
- **Priority:** **P0** (with DAT-001), **Severity:** **MEDIUM**.

### TEST-002 — No coverage gate

- **Category:** QA
- **Fix:** `pytest --cov=datavault --cov-report=term-missing --cov-fail-under=<current>` in the source job,
  ratcheting upward.
- **Priority:** **P4**, **Severity:** **LOW**.

### Verified on the release candidate, not just locally

`2.3.3` is the first release whose claims were re-proved on real benches: six database lanes (MariaDB 10.11 /
11.4 / 11.8, PostgreSQL 14 / 16 / 18) each install the app, migrate, run the suite, run the Desk + Studio
browser tests against a served site, and print `verify_install` — which now reports, on every lane:

```
standard documents: 18/18 present
Studio app vault (/vault): installed
  page Import Cockpit (/import): published
  page Vault Home (/home): published
search indexes: 12/12 present
Arabic catalogue: present
```

The three original faults were real and each hid the next: a `500` on the first login minutes after
`bench clear-cache` (transient, now retried), the Studio app sitting inside the Python package where
`frappe.studio.sync` never looks (`STUDIO-002`), and a standard Studio app being unbuildable on a fresh bench
whose `apps/frappe/studio/frontend` has no `node_modules` (`STUDIO-003`). What the audit called "the right
folder" in §6.3 was wrong; §6.3 is corrected above, and `StudioLocationTests` now fails any layout that puts the
export back inside the package.


### DOC-002 — Personal email in app metadata — **accepted, not changed**

- **Location:** `hooks.py:5` (`app_email`), `pyproject.toml:4` (packaging author).
- **Decision:** it is the maintainer's published contact and has been in the repository since the first commit;
  rewriting it now would remove a working contact without removing the address from history. Nothing is leaked
  that was not already public. If Datavault ever gets a project address, both fields change together.
- **Priority:** **P4**, **Severity:** **INFO**.

### PERF-001 … PERF-003, MAIN-001, UX-001, UX-002, TEST-003 … TEST-005

See §3, §5, §9, §10 — informational to low, no action required for release.

---

## 13. Feature completeness matrix

| Feature | Frontend | Backend | DB | External dep | Tests | Edge cases | Status | Outstanding |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Entry CRUD + Links | Desk + Vue | ✅ | ✅ | — | 19 py | ✅ | Complete | — |
| Value dedup + lookup | Desk + Vue | ✅ | ✅ | — | 9 py | ✅ | Complete | — |
| Search (6 modes, operators, quotes) | Desk + Vue | ✅ | ✅ | pg_trgm (optional) | 9 py + 27 bench | ✅ | Complete | — |
| Permissions / `not_checked` | — | ✅ framework | ✅ | — | 13 py | ✅ | Complete | — |
| Exports CSV/XLSX/JSON | Desk + Vue | ✅ | ✅ | openpyxl (optional) | 5 py | partial | Complete | state the 10,000-row cap in the README (PERF-001) |
| Native list/print overrides | Desk | ✅ 4 methods | ✅ | — | 20 py | ✅ | Complete | — |
| Excel import provider | Desk | ✅ | ✅ | — | 16 py | ✅ | Complete | — |
| Bulk create (encrypted queue) | — | ✅ | ✅ | Redis queue | 6 py | ✅ | Complete | — |
| SQLite importer (pause/lanes/resume) | Desk + Vue + Studio | ✅ | ✅ | SQLite file | 77 py + 26 js | ✅ | Complete (bench to re-run) | — |
| Capacity measurement | Vue | ✅ | ✅ | — | 19 py | ✅ | Complete | — |
| Workspace / sidebar / dock | Desk | ✅ | ✅ | — | 28 py | ✅ | Complete | — |
| **Number cards (6) / charts (4) / dashboard (1)** | Desk | ✅ files | ❌ not imported | — | 21 py (files) | — | **Defective** | `DAT-001` |
| Print format | Desk | ✅ | ✅ | — | covered | ✅ | Complete | — |
| Vue console/search/import pages | ✅ | ✅ | ✅ | — | 42 js | ✅ | Complete | — |
| Studio app (2 pages) | ✅ files | ✅ files | ❌ until migrate | vite build | 21 py (structure) | — | **Partial** | `DEP-001`, `UI-001` |
| Arabic / RTL | ✅ | ✅ | n/a | — | 16 py | ✅ | Complete | — |
| Maintenance commands | — | ✅ | ✅ | — | covered | ✅ | Complete | — |
| Search indexes | — | ✅ | ✅ | pg_trgm | 19 py | partial | Complete | `AVAIL-001` |
| Install verification | — | ❌ | — | — | — | — | **Missing** | `DEP-002` |

---

## 14. Remediation roadmap

### Phase 1 — Critical corrections (release 2.3.3)

| # | Action | Why | Complexity | Depends on |
| --- | --- | --- | --- | --- |
| 1 | Add `importable_doctypes = ["Number Card", "Dashboard Chart", "Dashboard"]` (`DAT-001`) | restores 11 documents on every site | S | ✅ 2.3.3 |
| 2 | Add `datavault/tests/test_fixture_import.py` (`TEST-001`) | makes Phase-1.1 permanent, and catches the next fixture in the wrong folder | S | ✅ 2.3.3 |
| 3 | Rewrite README §Upgrading and §Installation with `bench migrate` before `build`/`restart` (`DEP-001`) | the operator's two failures were documented away | S | ✅ 2.3.3 |
| 4 | Fix the Studio page routes to `/home` and `/import` and guard them (`UI-001`) | makes `/vault` and `/vault/import` resolve instead of demoting the links | S | ✅ 2.3.3 |
| 5 | `datavault.checks.verify_install` (`DEP-002`), non-fatal indexes (`AVAIL-001`), logged errors (`ERR-001`) | a site can be asked whether it is complete, and a restricted database can still upgrade | S | ✅ 2.3.3 |
| 6 | CHANGELOG 2.3.3 + version bump | release hygiene | S | ✅ 2.3.3 |

### Phase 2 — Functional completion (2.4.0)

6. `DEP-002` install verification command + `after_migrate` warning listing anything missing.
7. `UI-001` settle Studio deep links on a bench; ship `studio/vault/router.ts` if needed, then re-point the
   links at the deep routes.
8. Re-run the bench suites (search equivalence, import lanes, DocPerm) on MariaDB 11.8 and PostgreSQL 18 and
   record the numbers in `bench-evidence/` as a dated artifact (`PERF` evidence gap).

### Phase 3 — Quality and reliability

9. `AVAIL-001` make index creation non-fatal, with the exact remedy printed.
10. `ERR-001`/`ERR-002` log the swallowed errors and count skipped rows.
11. ✅ `TEST-002` coverage gate in the source job (2.3.3); `TEST-003` one Playwright case per Vue page (search, console,
    import) so template regressions are caught once, not once per database.

### Phase 4 — Performance and scalability

12. `PERF-001` state the 10,000-row export ceiling in the README's export table, and publish one measured
    10,000-row CSV/XLSX export timing so the ceiling is a number, not an assumption.
13. `PERF-002` measure workspace cold-paint count queries; consider `exact_total=0` for the cards.
14. `PERF-003` assert a query-count budget in the search API tests.

### Phase 5 — Architecture and maintainability

15. `MAIN-001` split the three Vue monoliths into the model + two or three components each, with the existing
    `.js` models as the seam (no behaviour change).
16. Replace the `try/except Exception` boundaries with named exceptions where the failure mode is known.

### Phase 6 — Advanced enhancements — **shipped in 2.4.0**

17. ✅ `bench datavault status|cleanup|purge` (`datavault/commands.py`); `status` exits 1 on an incomplete site,
    which is the gate a deploy script wants, and both destructive commands are dry runs without `--apply`.
18. ✅ Opt-in scheduled maintenance (`datavault/tasks.py`): `datavault_maintenance = 1` reports in the log,
    `= 2` deletes; nothing runs when the key is absent.
19. ✅ A Vault Health Desk page (`/desk/vault-health`) that renders the `verify_install` report — documents,
    Studio app and pages, indexes, pg_trgm state, catalogue, counts — through `datavault.api.health.vault_health`.
20. ✅ The stricter posture: `set-config datavault_hide_values_from_global_search 1` sets
    `in_global_search = 0` on the Entry and every value DocType on the next migrate, and removing the key
    restores the default. `datavault/privacy.py`.

### Still open after 2.4.0

- `MAIN-001`, second half: split the three Vue templates into components. The pure logic seam is done
  (`console_model.js`, `filter_model.js`, `progress_model.js`), so what remains is template surgery that only a
  browser can validate — worth a PR of its own rather than a blind 3,600-line change.
- `TEST-004`: the bench-only suites (search equivalence, import lanes, DocPerm) still need a site; that is a
  property of what they prove, not a gap that code can close.

---

## 15. Final technical assessment

| # | Dimension | Assessment |
| --- | --- | --- |
| 1 | **Maturity** | Late-beta for installation completeness, production-grade for the engine. Engine, permissions, import contract and translations are release-quality; the *packaging* of the Desk surfaces was not verified against the framework, which is what broke on a real site. |
| 2 | **Architecture** | Clear separation: API (`api/`), search (`search/`), import (`db_import*.py`, `import_*.py`), presentation (Vue pages + Studio). Framework extension is narrow and each override is tested. No circular imports observed; the DB dialect boundary is machine-enforced. |
| 3 | **Functional completeness** | High for the engine (22 of 22 features implemented), reduced by one packaging defect that removes 11 documents and one deployment step that removes the Studio app. |
| 4 | **Code quality** | Consistent, typed, translated, 18.3k Python lines with 393 tests. Seven broad `except Exception`, one silent skip, three large Vue components. |
| 5 | **Security** | No CRITICAL/HIGH exposure found. Framework authorization, POST-only value paths, encrypted bulk payloads, no repo secrets, pip-audit green. Residual risk is the deliberate plaintext-password design and its framework copies, documented with mitigations. |
| 6 | **Performance** | Indexed search with opt-in exact counts, batched/resumable import, lane sizing from measured capacity. Production numbers exist only as operator reports; no dated benchmark artifact in the repo. |
| 7 | **Testing** | Strong breadth (393 py + 42 js + 6 DBs + browser + semgrep + pip-audit) with negative controls. Missing: fixture-import contract (the actual root cause of this incident), coverage gate, per-page component tests. |
| 8 | **Reliability** | Import and search paths are resumable/idempotent; two observability gaps and one migrate-abort risk remain. |
| 9 | **Documentation** | Three genuinely deep documents (33 KB operations manual, databases, desk surfaces) and a complete Arabic catalogue; the upgrade path — the one page an existing operator reads — omitted the decisive command. |
| 10 | **Production readiness** | **Ready after Phase 1 (≈1 day of work).** Not production-ready as released: two advertised surfaces fail on an installed site, and the failure is invisible to the current test suite. |

**Verified vs unverified in this report.**

**Update (2.3.3).** Nine findings are closed with tests, one is withdrawn (`ERR-002`), and one
is diagnosed differently from the audit's working theory (`UI-001`). A browser test now proves
the Studio routing on a real site, and the source job carries a coverage floor. The scores in §1 move as follows: functional completeness 6 → 8,
reliability 6 → 8, documentation 6 → 8, production readiness 6.5 → **8.5**, with the remaining
gap being the bench-only evidence this sandbox cannot produce — one `bench migrate`, one
`verify_install`, and one direct load of `/vault/import` on a real site.


- `verified-repo`: all file, count, test and path claims; the fixture layout; the commented hook; the README gap.
- `verified-frappe`: the import contract (`IMPORTABLE_DOCTYPES`, `get_doc_files`, `make_records_in_module`), the
  Studio renderer's published-page requirement, the build's router-file behaviour.
- `reported`: the two browser errors, and the production import numbers from the earlier run.
- `unverified`: Studio deep-link routing after build; lane throughput in this sandbox; the remaining nineteen
  whitelisted methods' individual permission chains (framework-delegated by design).

No fixing was performed during this audit, and no claim above depends on a change made after `f487146`.
