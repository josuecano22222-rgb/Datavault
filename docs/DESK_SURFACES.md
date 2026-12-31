# Desk surfaces, the Vault Studio app, and which Frappe v16 feature does what

Datavault is a data app: the work is reading, filtering, importing, and printing entries and
their values. Frappe v16 offers several ways to put that work in front of a person — a
Workspace, its widgets, Desk Pages, a Dashboard, a Sidebar, Print Formats, and Studio pages.
This document says what this app ships on each of them, why a given surface was chosen, and
what is deliberately *not* built.

Everything below is a standard document in this repository, so `bench migrate` (or
`bench install-app`) puts it on a site and `git` carries it between sites. Nothing here is a
customization that lives only in a database.

## 1. The surface map

| Surface | Standard document(s) | What it gives you |
| --- | --- | --- |
| **Datavault Home** | `workspace/datavault_home/` | 17 shortcuts, 6 number cards, 4 charts, 3 quick lists, 2 link cards, 4 text blocks, and a link to the import ledger |
| **Vault Dashboard** | `dashboard/datavault_overview/` | The same cards and charts as one full-screen dashboard, for a wall display or a second monitor |
| Number cards | `number_card/{datavault_entries,draft_entries,submitted_entries,url_values,password_values,email_values}/` | Permission-checked counts, with monthly percentage stats on the value cards |
| Charts | `dashboard_chart/{entries_by_type,entries_by_naming_series,entries_over_time,entries_by_docstatus}/` | Group-by and time-series views of the entry table |
| Desk Pages | `page/{datavault_console,datavault_import,datavault_search}/` | The Vue console, the whole-database importer (including the import folder, its waiting/imported/deleted lists and its controls), and the search page |
| Sidebar | `sidebar/datavault/` | The module's own navigation, including a filtered **Draft Entries** link |
| Print Format | `print_format/datavault_entry_values/` | **Datavault Entry Values**, the default Entry print format |
| Studio app | `studio/vault/` | A standalone **Vault** app built in Frappe Studio, served at `/vault` |

## 2. Shortcuts: one per surface, not one per DocType

The workspace has a shortcut for every list a person actually opens, and a link for every
surface the app ships:

| Shortcut | Target | Notes |
| --- | --- | --- |
| New Entry | `Datavault Entry`, new | Opens the quick-entry dialog |
| All Entries | `Datavault Entry`, list | |
| Draft Entries | `Datavault Entry`, list + `docstatus = 0` | The count and the filter are the same filter |
| Submitted Entries | `Datavault Entry`, list + `docstatus = 1` | |
| Import Excel | `Data Import` | The framework's importer, with the Datavault template |
| Database Import | Page `datavault-import` | Lanes, pacing, pause, resume, cancel, failed rows |
| Advanced Search | Page `datavault-search` | |
| Vue Console | Page `datavault-console` | Live permissions, entries, graphs |
| Vault Dashboard | Dashboard `Datavault Overview` | |
| URL / Domain / Email / Username / Phone / Password / IP / Unknown Values | The eight value DocTypes, list | One per value type, because one per value type is what people ask for |

Two things make the filtered shortcuts honest, and both are framework behaviour rather than
this app's:

- A `Shortcut` has a `stats_filter` field. The Desk widget shows `COUNT` under that filter and,
  because the shortcut's type is `DocType`, pushes the same filter into the list as
  `frappe.route_options`. So **Draft Entries** reads "Draft Entries 1,204" and opens a list of
  exactly those 1,204 rows. No custom JavaScript, no saved filter that drifts.
- The count comes from `frappe.client.get_count`, which checks read permission on the DocType.
  A user who cannot read **Password Datavault** does not get a number for it either.

What has no shortcut, and should not have one: a *running import*. Import state is a job in
the cache with counters, a heartbeat, and controls — not a table of records. It is rendered by
the page that owns the job engine, and mirrored read-only in the Studio app. A shortcut to a
job would be a link to a snapshot that goes stale on the next batch.

The one import surface that *is* a record has a link: **Imported Artifacts** opens the
`Datavault Import Artifact` list. That table is the discovery ledger — one row per file in the
import folder, with its state (`Discovered`, `Imported`, `Changed`, `Missing`, `Failed`,
`Unsupported`), its fingerprint, and the job that imported it. A ledger row changes a few times
in a file's life; a job's counters change on every batch. Keeping them apart is why the page can
poll the folder cheaply and the list view stays readable, and why the panel on **Database
Import** (added in 2.5.0) is a section of that page rather than a page of its own: discovery is
the first step of the import it belongs to.

## 3. Widgets

- **Number cards** count a DocType with a stored filter: entries, drafts, submitted entries,
  and the three value types people ask about first (URL, password, email). The value cards turn
  on `show_percentage_stats: Monthly`, so "URL Values 41,208" also says whether that is up or
  down on last month.
- **Charts** are `Group By` over `type`, `naming_series`, and `domain_name`, plus a monthly
  `Count` timeseries over `creation` for the last year. All four read columns that exist on
  **Datavault Entry** — `datavault/tests/test_desk_surfaces.py` fails if a column is renamed out
  from under one of them, and it holds group-by charts to the stricter rule: Frappe's chart `get`
  reads the grouped column's fieldtype, so a group-by chart over `docstatus` — a real column, but
  not a DocType field — raises instead of charting.
- **Quick lists** show the eight most recent rows of a DocType: recent entries, recent drafts
  (`{"docstatus": 0}`), and recent URL values.
- **The dashboard** exists because a workspace is a page you scroll and a dashboard is a page a
  NOC can leave open. It links only assets that exist, which the test also checks.

## 4. What `bench migrate` imports, and what it does not

Frappe imports an app's standard documents from folder names it chooses, and the walks are
narrow. `frappe.model.sync.sync_for` walks each module for `IMPORTABLE_DOCTYPES` plus any DocType
an app adds with `hooks.importable_doctypes`, then walks the app root for `APP_ROOTED_DOCTYPES`
only (dock, sidebar). **Number Card and Dashboard Chart are in neither list**: since v15 the
framework reads them from the pre-export names (`number card/`, `dashboard chart/`) via
`frappe.utils.dashboard.sync_dashboards`, while this app ships the layout the exporter writes
(`number_card/`, `dashboard_chart/`). It therefore declares those two in
`hooks.importable_doctypes`, in import order, so the cards and charts exist before the dashboard
that links them.

**The Dashboard is the exception, and it takes two names to keep.** `sync_dashboards` reads it
from `<module>_dashboard/`, and `frappe.model.sync.remove_orphan_entities` deletes a standard
Dashboard unless `create_entity_file_map` finds its file under a folder matching `*_dashboard`.
A dashboard in a plain `dashboard/` folder is therefore imported by the sync and deleted by the
reaper **in the same migrate** — cards and charts survive, the dashboard never appears, and Desk
answers "No dashboard named Datavault Overview". This app ships
`datavault/datavault_dashboard/datavault_overview/…`, which is the one name both walks accept.

`datavault/tests/test_fixture_import.py` carries both framework lists and fails when a shipped
fixture folder is in neither, which is the check the surface tests could not make: they compare
the files with each other and never ask whether Frappe reads the folder at all.

## 5. The Vault Studio app

Frappe v16.60 moved Studio into the framework: it is a page builder that stores apps as
`Studio App` and `Studio Page` records and serves them at their own routes. This app ships one,
as a **standard** app, in `studio/vault/` — at the app's source root, beside the Python package,
because `frappe.studio.sync` reads `get_app_source_path(app, "studio")`, i.e. one level above the
package (`get_app_path(app, "..")`). An export written inside the package is never scanned: no
import, no build, and `/vault` answers 404 on every site.

```text
studio/vault/vault.json                                            Studio App (route: vault)
studio/vault/studio_page/vault_home/vault_home.json                Studio Page (/home)   -> /vault
studio/vault/studio_page/import_cockpit/import_cockpit.json        Studio Page (/import) -> /vault/import
```

A page's stored `route` is **relative to the app route**, and the URL is the two joined. The
built app does `createWebHistory('/' + app.route)` and gives every page the stored `route` as its
vue-router path (`studio/frontend/src/runtime/router/app_router.ts`), so a page stored as
`/vault/import` would only match `/vault/vault/import` and the real URL would render the app's
Not Found page. The editor generates routes that way too — `camel_case_to_kebab_case(title)` with
a leading slash and no prefix — and `test_fixture_import.py` now refuses a shipped route that
repeats the app route.

That layout is the one Studio itself writes for a standard app (`frappe/studio/export.py`):
the app document at the root of the folder and one folder per page under `studio_page/`. Because
the files are in the app:

- `bench migrate` imports them — the framework registers `frappe.studio.sync.after_migrate` and
  `after_app_install`, which read every installed app's `studio/` folder. A site that was updated
  without a migrate has the app in `apps.txt` and no `Studio App` record, so `/<route>` falls
  through to Frappe's own 404. `datavault.checks.verify_install` names that state in one line.
- `bench build` bundles them — `frappe.studio.build.after_app_build` builds the exported pages
  of every built app, so a broken page is a failed build rather than a blank screen.
- `git` is the source of truth, exactly like a DocType.

**What the pages are.** *Vault Home* is the front door: the four actions people open the app
for (new entry, advanced search, database import, console) and two live lists — the current
user's recent imports from `datavault.db_import.list_database_import_jobs`, and the eight most
recent entries from `frappe.client.get_list`. *Import Cockpit* is the same job list with the
clock, the rate, and the failure count, plus a button to the Desk page that owns the controls.
Both pages read whitelisted, permission-checked methods; neither has its own data access.

**How to edit it.** On a site with developer mode:

```bash
bench --site <site> watch-studio      # beside `bench start`
```

The watcher imports what you change on disk and hot-reloads the editors. Editing the pages in
Studio in production is not possible by design: a standard page can only be saved with
developer mode on (`validate_standard_app_change`), and the export only writes files in
developer mode (`can_export`). A production site **serves** the app; it does not edit it.

**What it is not.** It is not a second importer. The import engine, its lanes, its pacing, and
its pause/resume/cancel controls live in the Desk page, which owns the job and its heartbeat;
the Studio app shows the same status and links to the controls. It is also not a replacement
for the DocType forms — an entry with eight link fields is better served by the Desk form than
by a hand-laid-out block tree.

**Turning it off.** It is one folder. Delete `studio/` and run `bench migrate`; the
framework removes orphaned standard apps and pages whose files are gone
(`frappe.studio.sync.remove_orphaned_apps_and_pages`).

## 6. Frappe v16 features that were considered

| Feature | Decision |
| --- | --- |
| Workspace, Shortcuts with `stats_filter`, Number Cards, Dashboard Charts, Dashboards, Quick Lists, Sidebar | **Used.** All native, all standard documents, all permission-checked by the framework |
| Desk Pages + Vue components | **Used** for the three surfaces that need behaviour, not layout: the importer, the console, the search page |
| Frappe Studio | **Used** for one app (`studio/vault/`), read-only over the same APIs |
| Print Format | **Used**: `Datavault Entry Values` is the default Entry print format |
| Server Scripts / API Resources | **API Resources** are used as Studio's data source. No Server Scripts: the endpoints are Python in this app, so they are tested, typed, and versioned |
| Insights dashboards and drill-down | **Not adopted.** They need the separate Insights app; the equivalent here is a Dashboard plus the Desk list's own filters |
| Flow (AI harness) and its MCP endpoint | **Not adopted.** Both are generic framework tooling; nothing in the entry or import path needs an agent to run it |
| Web Forms | **Not adopted.** A public form that writes link-bearing entries with value-level permissions is a different security review, not a layout choice |
| Child-table Excel importer | **Not adopted for entries.** Entries are not a child table, and the app's own importer does what the framework's does plus lanes, pacing, resume, and failure reasons |

## 7. Translation of these surfaces

Everything above is Arabic-ready, and the release check is a test rather than a review:

- **Labels** (shortcuts, links, cards, charts, quick lists, sidebar items, dashboards, DocType
  names, field labels, descriptions, Select options, role names) are extracted by Frappe's own
  extractors and translated in `datavault/locale/ar.po`, with `datavault/translations/ar.csv`
  beside it for the runtime that Frappe v16 actually reads.
- **Desk text blocks** must be `paragraph` blocks, not `text`: the Desk renders (and Frappe
  extracts) `header` and `paragraph`, so a `text` block is invisible *and* untranslatable. This
  release fixes that for the specification and permission blocks. Their text stays the **English
  msgid** in the JSON, because `Paragraph` renders `__(data.text)` — the whole stored HTML is the
  lookup key — so the catalog translates it and an English site still reads English.
- **Studio pages are the exception, and it is a framework limit.** A Studio page's props are
  evaluated against a scope that holds only the page's resources, variables, and
  `{toast, call}` (`studio/frontend/src/runtime/utils/globalUtils.ts`), and
  `frappe/gettext/extractors/` has no Studio extractor — so `{{ t('…') }}` in a page resolves to
  nothing and the text renders verbatim. Their literals therefore stay as written, and a test
  refuses a translator binding there rather than letting a page render blank labels. The Desk
  workspace and dashboard that carry the same information are the translated route.
- **Direction**: the app's own styles use logical properties (`text-align: start`,
  `margin-inline-start`, `border-inline-start`) so the interface mirrors correctly in Arabic, and
  a test refuses the physical `left`/`right` forms.

`datavault/tests/test_translation.py` also fails when a UI string has no entry, when an entry is
no longer used, or when a translation changes its source's `{0}` placeholders or HTML tags.

## 8. What is verified, and what is not

`datavault/tests/test_desk_surfaces.py` reads these files and fails when:

- a shortcut, workspace link, sidebar item, or dashboard points at a DocType, page, workspace,
  dashboard, or URL that does not exist;
- a `stats_filter`, quick-list filter, or number-card filter names a column the DocType does not
  have;
- a chart groups by, or a timeseries chart counts over, a column that does not exist;
- a block on the workspace page names a widget that is not declared, or a declared widget is
  never placed;
- **every** page, DocType, and dashboard this app ships is reachable from the workspace;
- the Studio app is not a standard app of this app, its `app_home` is not one of its pages, a
  page id repeats, a page route is missing its leading slash, collides with the app route, or
  repeats it (see section 4), a
  block uses a component that Studio does not ship or an id that repeats, a resource is
  malformed, a binding names something that is not a resource or a page variable, an API
  resource points at a `datavault.*` function that no longer exists, or a page navigates with a
  router push instead of a URL for a Desk route.

`datavault/tests/test_fixture_import.py` adds the contract those tests lack, and
`datavault/tests/test_install_checks.py` drives the site-side check against a fake site. Both
are bench-free. `bench --site <site> execute datavault.checks.verify_install` is the same check
against a real site, and its report is what an operator should read first.

The tests are bench-free: they are JSON and source checks, and they run without a database.
What they cannot prove is how the pages *look* or that the framework bundles them. The CI
server jobs do that part for real — `install-app datavault` (which runs the install hooks),
`bench build`, and `.github/scripts/lifecycle.sh`, which migrates the site, uninstalls the app,
migrates again (which must remove the Studio app and its pages as orphans), restores a backup,
and reinstalls. There is no browser test for the Studio pages; the Desk pages keep theirs.
