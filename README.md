### Datavault

Secure Data Management Platform

### Installation

You can install this app using the [bench](https://github.com/frappe/bench) CLI:

```bash
cd $PATH_TO_YOUR_BENCH
bench get-app $URL_OF_THIS_REPO --branch main
bench install-app datavault
```

Datavault runs on MariaDB and PostgreSQL. The choice is made when the site is created and
cannot be changed in its configuration later. See
[MariaDB and PostgreSQL](docs/DATABASES.md).

**One step for the Studio app, once per bench.** `bench build` bundles `vault` with frappe's Studio
builder, which runs vite from `apps/frappe/studio/frontend` — a standalone Node package that a
fresh bench does not install. Run `cd apps/frappe/studio/frontend && yarn install` before the first
`bench build`; without it the build stops with `StudioAppBuildError: build failed for app 'vault'`
and `bench build` fails with it. Every Desk surface, the Vue pages and the API work without that
bundle; `/vault` is the one surface that needs it.

`bench install-app` migrates the site, and that migrate is what creates the app's **standard
documents**: the Workspace, the Sidebar, the Dock, the print format, the six number cards, the
four Dashboard Charts, the Vault Dashboard, and the Studio app at `/vault`. They are documents,
not code, so they live in the site's database; the files in this repository are their source.
After any update, run `bench --site <site> migrate` before `bench build` and `bench restart`.
Skipping it is what produces "No dashboard named Datavault Overview" on the dashboard and a 404
on `/vault`: the app is installed, its documents are not.

### Verifying an installation

One command answers whether a site has everything this app ships:

```bash
bench --site <site> execute datavault.checks.verify_install
```

It prints one line per surface — standard documents, the Studio app and its pages, the search
indexes, and the Arabic catalogue — names anything missing, and returns the same report as a
dictionary so a deploy script can fail on `ok`. It only reads: it creates no document and no
index. If it reports missing documents, run `bench migrate` and ask again; if it reports missing
indexes, the database user may not run DDL, and the message carries the statements to hand to a
database administrator.

### Frappe Desk navigation

The app ships a Datavault Apps-screen icon, a standard **Datavault Home**
Workspace, a module Sidebar, and an app Dock for current Frappe v16 Desk
navigation. Open **Apps → Datavault** to reach the Workspace and the **Datavault
Console**. The legacy Desktop Icon grid is not required for new installations.

The Workspace is the app's index: a shortcut for every list people open (all
entries, drafts, submitted entries, and one per value DocType), a shortcut for every
Page, a shortcut to the **Vault Dashboard**, six number cards, four charts, three
quick lists, and link cards. Filtered shortcuts use the framework's own
`stats_filter`, so the number under the shortcut and the list it opens are the same
filter, and both are permission-checked. A **Vault** app built in Frappe Studio
ships in `studio/vault/` (at the app's source root, where the framework looks for it) and is served
at `/vault`; `bench migrate` imports it and
`bench build` bundles it, and it reads the same APIs as the Desk.

The console and search page use Vue single-file components bundled by Frappe;
run `bench build` after changing frontend source. Native Workspace number cards,
charts, recent-entry quick lists, tool cards, and specification blocks use the
same DocType permissions as the rest of Desk.

[Desk surfaces and the Studio app](docs/DESK_SURFACES.md) lists every surface this
app ships, why each one exists, which Frappe v16 feature it uses, and which
features were deliberately left out.

### Excel import

Open **Datavault Entry → Import Excel** (or use **Data Import** and select
**Datavault Entry**). Upload an `.xlsx`, `.xls`, or `.csv` file. The supplied
headers are recognized automatically:

`Url Name`, `Domain Name`, `Email Address`, `Username`, `Phone`, `Password`,
`Ipv4 OR Ipv6`, and `Unknown`.

A **Type** column is optional. When it is absent, Datavault infers the type from
each row's populated fields. Datavault supports all 56 valid combinations of one
or more login identifiers (Email Address, Username, and/or Phone), required
Password, optional URL and Domain, and optional IPv4/IPv6. `Unknown` is optional
and does not affect inference. Rows with missing required values, invalid IP
addresses, or no identifiable login fields still produce row errors; valid rows
can be imported independently. An explicit **Type** column can disambiguate rows
whose populated fields are incomplete. A populated unmapped or unsupported
column must be mapped or explicitly excluded in the preview before import, so
values are not silently lost.

Values are matched against the authoritative fields of the existing specialized
DocTypes and reused when possible. Spreadsheet cells and API `values` are raw
text, including for non-password fields. During spreadsheet import only, a
renamed existing non-password record may also be selected by its original import
name; the cell retains that original import name. Raw API and model values stay
authoritative, and all record selections use explicit API `links`/`link_name`
mappings. Password values remain plaintext (including whitespace), and password
document names remain opaque; they never gain implicit name-based selection.

#### Updating by import

**Update Existing Records** and **Insert or Update Records** need no Entry ID. Each row
finds its entry like this:

1. An **Entry ID** or **ID** column decides by itself.
2. Otherwise the entry must have every URL, domain, email address, username, phone, and
   IP address given in the row. **Unknown** is used only if none of those is given.
   An entry with exactly these fields goes before entries that have more.
3. If several entries still match, the one that already has the row's password is used.

A row that matches several entries is refused and the message lists their IDs, because
guessing could overwrite the wrong password. The same goes for a row with only a password.

An update row needs only the values that identify the entry and those that change.
Empty cells keep what is stored. To add or change a value that identifies the entry, such
as its phone number, use the ID: without it, the row describes an entry that does not
exist. New kinds of values extend the entry's type; to remove a value, state a **Type**
without it.

| Import type | No entry matches | Notes |
| --- | --- | --- |
| Insert New Records | A new entry is created | An ID in the file is not used, unless that entry exists: then the row is refused |
| Update Existing Records | The row is refused | |
| Insert or Update Records | A new entry is created | A complete row only updates an entry with the same fields. Use Insert New Records to store several passwords for one login |

### Direct database import

A whole-database load skips the workbook parser. The Rust CLI `datavault organize`
(in `record_parser`) turns organized files into a SQLite artifact, and Frappe reads
that artifact directly.

#### Point at a folder instead of a file

`set-config datavault_import_artifacts_path /home/frappe/artifacts` and the **Datavault
Import** page lists every database in that folder: what is waiting, what has been
imported, what was deleted after its import, and what is not one of its artifacts. Each
file is read — header, schema, row count — so a renamed artifact is still recognized and
a `.sqlite` that is not yours is not offered.

An import is recorded against the file's path *and* its content, so nothing is imported
twice: a file that was already imported is not offered again, a copy elsewhere in the
folder is matched to the original, a re-exported file comes back as **Changed**, and a
file deleted after its import stays on record as **Deleted** instead of failing. Set
`datavault_import_auto` to `1` (record and log) or `2` (also queue the imports) to run the
same discovery hourly without opening the page. Path confinement, read-only opens, and
the import permission are the same as for a hand-typed path. The runbook is in
[docs/DB_IMPORT_OPERATIONS.md](docs/DB_IMPORT_OPERATIONS.md#part-3--the-import-folder-discovery-without-naming-files).

#### The artifact contract

The producer is [`record_parser`](https://github.com/RussellTCrivello/record_parser):
`datavault organize` writes a staging SQLite file whose `frappe_import` table holds
the provider fieldnames:

`row_id`, `source_record_id`, `source_path`, `source_line`, `entry_id`,
`naming_series`, `type`, `url_name`, `domain_name`, `email_address`, `username`,
`phone`, `password`, `ipv4_or_ipv6`, `unknown`.

That table is the contract, and it is pinned by a test that writes the artifact with
the producer's own DDL and insert statement (`SCHEMA_SQL` and `INSERT_ROW_SQL` in its
`src/organize.rs`): `row_id INTEGER PRIMARY KEY`, `source_record_id INTEGER NOT NULL`,
every other column `TEXT NOT NULL DEFAULT ''`, plus an index on the provenance
columns. The producer always writes `entry_id` and `naming_series` blank, and derives
`type` from the populated values.

Multi-value fields are exploded upstream, so every row holds one value per field.

- `row_id` is the integer ordering key. Rows are read and committed in this order,
  which is what makes `start_after` a resume point.
- `entry_id` becomes the import's **Entry ID** column. Leave it empty on a load that
  only inserts.
- `type` is optional; without it the type is inferred from the row's populated
  fields, exactly as for a spreadsheet row.
- `source_record_id`, `source_path`, and `source_line` are provenance. They label a
  failed row and are never imported; an artifact may omit them for privacy.
- Empty cells are dropped, so an update keeps the value already stored.
- The file is opened read-only (`mode=ro`). An import never modifies the artifact.

Every non-provenance column must be present, and the reader refuses the file with a
message naming the missing ones. Each row is still handed to
`DatavaultEntryImportProvider.import_row`, so validation, type inference, value
reuse, password handling, and permission checks are the same as in the Excel path.

The producer also writes two audit tables, and both are read so a run can be checked
before it starts:

- `organize_summary` holds counts and names only (`format`, `records_read`,
  `records_organized`, `records_skipped`, `rows_written`, `rows_capped`,
  `max_expansions`, and the per-reason skip and reject counts). Its `format` marker is
  `frappe_import/1`; a marker this app does not know is refused with a message naming
  it, because a future format may change what a column means rather than its name. An
  artifact without the table (trimmed or hand-made) is read as before.
- `import_skipped` holds the records that could not become a row, with a value-free
  reason (`missing_password` or `missing_identifier`).

`inspect_database_api` returns that summary, the skipped breakdown, and the provider's
preview warnings, and the import page shows them behind **Check artifact**. Nothing in
either table holds a stored value.

#### Running it

```bash
bench --site <site> execute datavault.db_import.import_database --kwargs "{'source_path': '/path/artifact.sqlite', 'import_type': 'insert'}"
```

`import_type` is `insert`, `update`, or `upsert`; the Frappe labels **Insert New
Records**, **Update Existing Records**, and **Insert or Update Records** work too.
An update row finds its entry by the rules above (an ID, or the values in the row),
so re-running the same artifact with `import_type='upsert'` updates those entries
instead of creating a second copy.

Optional keyword arguments:

| Argument | Default | Meaning |
| --- | --- | --- |
| `batch_size` | 500 | Rows per transaction, capped at 5000, with one commit per batch |
| `limit` | 0 (all rows) | Import at most this many rows |
| `start_after` | 0 | Resume after this `row_id` |
| `dry_run` | `False` | Report what each row would do; nothing is inserted, updated, or committed |
| `background` | `False` | Queue the load on Frappe's long queue instead of running in the console |
| `rows_per_second` | 0 (no limit) | Pace the import from the start; `set_database_import_pacing` changes it while it runs |

Resuming is safe because order and commits follow `row_id`: pass the `last_row_id`
of one session as `start_after` of the next. A dry run performs the update-target
lookup and the row analysis only, so it writes no records and no commits and still
reports every row as created, updated, or failed.

A failing row never stops its batch. The result counts every row and `state` is
`completed` or `completed_with_errors`; each failure carries its `row_id`, its
provenance, and a value-free message. Stored values are never logged or returned:
a validation message is shown, and any other exception is reported by class name
only. A batch that loses a race with another transaction is retried with a fresh
transaction, and a savepoint per row keeps a PostgreSQL transaction usable after a
bad row.

#### Watching and controlling a run

Every run has a job id and publishes its status to the site cache, whether it runs
inline or on the long queue. A status carries the state, the counters, the clock, and
what a person watches:

```json
{"job_id": "3f9c0d8a4b7e2c15", "state": "running", "processed": 12500, "total": 40000,
 "remaining": 27500, "percent": 31.3, "elapsed_seconds": 214.5, "rows_per_second": 58.3,
 "eta_seconds": 472.1, "created": 12480, "updated": 1, "failed": 19,
 "retryable_failures": 19, "is_stale": false, "batch_size": 500, "dry_run": false,
 "import_type": "upsert", "last_row_id": 12734, "pause_requested": false}
```

- `elapsed_seconds` counts only time spent working. A pause stops the clock, so the
  reported speed and the time left stay honest instead of decaying while it waits.
- `is_stale` turns true when a running job has not reported for three minutes, so a
  worker that died is visible instead of looking merely slow. `list_database_import_jobs`
  keeps the newest 20 jobs of the current user for the Desk page, and a job's status
  expires after a day.
- `state` is `queued`, `running`, `paused`, `cancelled`, `failed`, `completed`, or
  `completed_with_errors`.

**Pause is graceful.** The worker stops at the next checkpoint (every 500 rows, or
every 100 while a pace is set), commits the rows in flight, records `last_row_id`, and
reports `paused`. `resume` continues from that row, so no row is imported twice and
none is lost. **Cancel** commits the same way but reports `cancelled` and cannot be
resumed. **Retry** imports only the rows a job reported as failed, as a new job linked
by `retry_of`; the last 900 failed row ids are kept for it. **Pacing** sets a
rows-per-second ceiling: while a pace is set, every checkpoint commits, which keeps
transactions short and the observed rate smooth, and the pace can be lowered, raised,
or cleared while the import runs.

From the bench console:

```bash
# Start a paced background load, then read and steer it by its job id.
bench --site <site> execute datavault.db_import.import_database --kwargs "{'source_path': '/path/artifact.sqlite', 'import_type': 'upsert', 'rows_per_second': 200, 'background': True}"
bench --site <site> execute datavault.db_import.get_database_import_status --kwargs "{'job_id': '<job id>'}"
bench --site <site> execute datavault.db_import.pause_database_import --kwargs "{'job_id': '<job id>'}"
bench --site <site> execute datavault.db_import.resume_database_import --kwargs "{'job_id': '<job id>'}"
```

The same controls are reachable from the API for an operator who has put the artifact
on the server:

| Method | Kind | Meaning |
| --- | --- | --- |
| `import_database_api` | `POST` | Start a load, in the background by default, and return its first status |
| `get_database_import_status` | `GET` | Counters, clock, and controls of one job of the current user |
| `list_database_import_jobs` | `GET` | The current user's newest 20 jobs |
| `pause_database_import` | `POST` | Stop after the rows in flight, keep the position |
| `resume_database_import` | `POST` | Continue a paused or failed job from its last committed row |
| `cancel_database_import` | `POST` | Stop for good after the rows in flight |
| `retry_failed_database_import` | `POST` | Import only the rows that job reported as failed |
| `set_database_import_pacing` | `POST` | Set or clear a running job's rows per second |
| `inspect_database_api` | `GET` | Row count, columns, and the provider's preview warnings for the first rows |

Every method requires the `import` right on **Datavault Entry** plus `create` or
`write`, the same combination Frappe's Data Import checks. A job's cache key includes
the user who started it, so one user cannot read or steer another user's import: an
unknown and another user's job both answer "status was not found".

The Excel/CSV path above is unchanged: Data Import, the provider, and the
whitespace-preserving reader still handle `.xlsx`, `.xls`, and `.csv` exactly as
before.

#### The import page

`docs/DB_IMPORT_OPERATIONS.md` is the runbook: install, test, run, watch, pause, resume,
retry, verify, and troubleshoot, with the exact commands and their expected output.

**Datavault Import** (System Manager) is a Vue page in Frappe's native Page shell, so
it needs no separate application. It polls the status about once a second and shows
the progress bar, the ticking elapsed clock, the time left, the average speed, the
created, updated, failed, and remaining counters, and the failed-row table. A running
import can be paused, resumed, cancelled, retried, and paced from the page, and the
recent imports of the current user are listed below with their state. **Check artifact**
describes the file before a run: its row count, the format marker, and what the
organizer skipped (for example `2 missing_password`). After changing the frontend
source, run:

```bash
bench build
```


### Native list, export, and print

The Entry list keeps Frappe's native filters, Data Import, export, and print
actions. List/Data Import exports resolve specialized Links to their original
values after Frappe's permission checks; other DocTypes continue through the
native exporters. CSV, Excel, report-view, and background exports use the same
permission-aware value resolution. Password whitespace is preserved, and
unauthorized specialized values are omitted rather than exposed as Link IDs.

**Datavault Entry Values** is the default Entry Print Format. Printing uses the
same permission checks and omits values the current user cannot read. The form
resolves manual input as raw text and autocomplete selections as explicit Links.
Typed text is sent with the Entry and resolved in the same transaction, so a
rejected save creates no value records. Selected Links use server-issued,
short-lived resolution grants; a browser-supplied raw/Link mode or grant token is never treated as authority by itself. In
particular, an opaque password document name is never inferred from raw password
text.

### Vue search and export

Open **Datavault Search** in Desk. The page uses Frappe's native Page shell and a
Vue single-file component bundled with `bench build`; it does not load Vue from a
CDN. After changing the frontend source, run:

```bash
bench build
```

The toolbar retains the server-side query parser, match modes, scopes, sorting,
pagination, and exclusion expressions. The console additionally provides recent
entries, permission badges, native CSV export, SVG type/naming-series summaries,
Desk routing, and detailed operating specifications. **Advanced** opens a recursive
filter builder with:

- AND/OR groups and NOT negation, nested up to six levels;
- field-specific contains, exact, prefix, suffix, multi-value, date-range, and
  empty/not-empty operators;
- combination types, naming series, record status, and all permitted specialized
  value fields; and
- quick filters for the original single-value date/type/status controls.

Filter values are sent to the secured search API as bound parameters. Password
filters match the authoritative plaintext value, never the opaque Password
Datavault document name. Incomplete draft conditions are reported instead of
being silently discarded. Browser preferences contain only non-secret display
and scope settings.

### Operator surface

Everything below runs on the bench host. None of it is reachable over HTTP beyond the one Desk
page, and none of it prints a stored value.

```bash
bench --site <site> datavault status            # what this site is missing; exits 1 if incomplete
bench --site <site> datavault status --json     # the same report, for a deploy script
bench --site <site> datavault cleanup           # dry run: value records no Entry refers to
bench --site <site> datavault cleanup --apply   # … delete them (older than 7 days by default)
bench --site <site> datavault purge             # dry run: old Deleted Document copies
bench --site <site> datavault purge --apply     # … delete them (older than 30 days by default)
```

`status` is `datavault.checks.verify_install` behind a command name: standard documents, the Studio
app and its pages, the search indexes, and the Arabic catalogue. The same report is on the Desk at
**Datavault → Vault Health**, with the engine and a row count per surface.

Two opt-in switches live in the site configuration, and both are off until a site sets them:

| Key | Effect |
| --- | --- |
| `datavault_hide_values_from_global_search` | `1` sets `in_global_search = 0` on the Entry and every value DocType on the next migrate, so saved text stops appearing in the awesome bar. Removing the key restores the default. |
| `datavault_maintenance` | `1` runs the two cleanups nightly and logs the report; `2` also deletes. Unset means the scheduler does nothing. |

```bash
bench --site <site> set-config datavault_hide_values_from_global_search 1
bench --site <site> set-config datavault_maintenance 1
bench --site <site> migrate
```

### Translation

Datavault uses Frappe's gettext workflow rather than a separate translation
runtime. Python validation and API messages use `_()`, Desk JavaScript and Vue
strings use `__()`, and DocType, workspace, sidebar, print-format, and Studio
text is provided through Frappe's standard extractors. Translation values and
secret Datavault data are kept separate; saved values are never treated as UI
messages.

Two catalogs carry the Arabic interface, and `datavault/tests/test_translation.py`
keeps them honest:

- **`datavault/translations/ar.csv`** is what Frappe v16 loads at runtime
  (`get_translations_from_csv`). It is generated from the `.po`, so Arabic works
  on a site without a compile step.
- **`datavault/locale/ar.po`** is the source catalog and the input for
  `bench compile-po-to-mo`. Frappe loads a compiled `.mo` on top of the CSV; both
  come from the same 629 messages, so they agree whichever one a site uses.

Every string the Desk and the Vue interfaces show has an entry: the workspace
(shortcut, link, card, chart and quick-list labels, and the header and paragraph
text blocks, which the Desk translates through `__()`), number cards, charts,
dashboards, the sidebar, DocType names, field labels, descriptions, Select
options, role names, print formats, and the Vue console, search, and import
pages. One exception is documented rather than hidden: **Frappe Studio page
text is not translatable in v16** — `studio/frontend/src/runtime/utils/globalUtils.ts`
puts only `toast` and `call` in a page's scope, and there is no Studio extractor
in `frappe/gettext/extractors/`, so a `{{ t('…') }}` binding there resolves to
nothing. The Studio pages therefore carry their text verbatim, and the Desk
workspace and dashboard that show the same information are the translated
route. The same test fails the build if a new UI string has
no entry, if an entry is no longer used, or if a translation changes the
placeholders (`{0}`) or the HTML tags of its source.

Arabic is right-to-left, so the app's own styles use logical properties
(`text-align: start`, `margin-inline-start`, `border-inline-start`) rather than
`left`/`right`; the test refuses the physical ones.

To regenerate after adding or changing translatable source text, on a bench:

```bash
bench generate-pot-file --app datavault
bench update-po-files --app datavault --locale ar
bench compile-po-to-mo --app datavault --locale ar
bench build --app datavault
```

Then regenerate `datavault/translations/ar.csv` from the PO — the test shows
every message it must contain. Set the site user's language to Arabic (`ar`) to
preview it. The same workflow applies to other locales; create a new catalog with
`bench create-po-file <locale> --app datavault`, and add its CSV beside the
Arabic one. A locale without a catalog falls back to the English source.

To update an existing bench checkout, run these commands from its app directory (with no uncommitted local changes):

```bash
cd <frappe-bench>/apps/datavault
git pull --ff-only origin main
cd ../..
bench --site <site-name> migrate
bench build --app datavault
bench --site <site-name> clear-cache
```

**Export** opens a dialog for CSV, XLSX, or JSON, optional column selection, a
10,000-row server bound, and either all filtered results or checked rows across
pages. CSV remains the default. Exports contain the original plaintext values,
including passwords, when the authenticated user has the ordinary DocType read
permissions; there is no password-specific export restriction. Unauthorized
specialized values are not returned. Every export is recorded in Frappe's Access
Log with its format, columns, and row count, but never its search text. XLSX
export requires `openpyxl` in the
Frappe environment.

| Format | 10,000 rows, one request | Payload | Transport |
| --- | --- | --- | --- |
| CSV | ~55 ms of encoding | 1.7 MB | text |
| JSON | ~20 ms of encoding | 2.7 MB | text |
| XLSX | ~1.0 s of encoding | 361 KB, 482 KB as base64 | base64 inside the JSON response |

The 10,000-row bound is the ceiling, not a target: a request above it is refused
rather than truncated, and the numbers above are encoding cost only — measured on
the 8-column table `scripts/export_benchmark.py` generates, with no database,
HTTP, or permission layer. Reproduce them with
`python3 scripts/export_benchmark.py`; `docs/PERFORMANCE.md` has the method and
the rest of the measurements.

The structured filter API accepts the same tree as `filter_groups`, for example:

```json
{
  "match": "all",
  "conditions": [
    {"field": "email", "operator": "contains", "value": "example"},
    {"field": "creation", "operator": "between", "value": ["2026-01-01", "2026-12-31"]}
  ],
  "groups": [
    {
      "match": "any",
      "negate": true,
      "conditions": [
        {"field": "type", "operator": "in", "value": ["USERNAME_PASSWORD"]}
      ]
    }
  ]
}
```

### API notes

- A value matching an existing one except for case, accents, or trailing spaces is
  refused with an explanation, because the database cannot store both. Domains,
  email addresses, and IPv6 addresses ignore case and reuse the existing record.
- Methods that change data or receive stored values accept **POST** only, so that
  no value ends up in a URL, a web server log, or browser history. These are
  `create_entry`, `update_entry`, `resolve_link`, `validate_entry`,
  `lookup_value`, `find_or_create_value`, `bulk_create_entries`,
  `retry_failed_entries`, every search method, and `export_search_results`.
- When two requests write related data at the same moment, the losing one starts
  again by itself. If that keeps failing, or if the call is part of a larger
  transaction, it returns HTTP 409 and saves nothing. Repeat the request.
- Search methods accept `exact_total=0`. Counting then stops at 1,000 matches (later on
  deep pages), and `total_is_exact` is false. The search page uses this and shows
  `1000+`. Without it, totals are exact, which takes about a second per million entries
  for very common terms.
- Search ignores case on both databases, also in passwords. The remaining differences
  are listed in [MariaDB and PostgreSQL](docs/DATABASES.md#differences-that-remain).
- Usernames, URLs, and other non-password values that contain HTML tags are refused.
  Frappe would otherwise rewrite them without warning. Passwords may contain HTML.
- To copy an Entry in code, use `create_entry` with `links`. `frappe.copy_doc`
  followed by `insert` is refused, because it would store the password record's ID.
- Text in quotes is always literal in a search: `"a:b"` finds `a:b`, while
  `username:"a:b"` limits it to one field. Spaces inside quotes are kept. IPv6
  addresses can be typed without quotes.
- An `idempotency_key` is remembered for 24 hours, starting when its entry is
  committed. Retrying after a timeout or rollback therefore creates the missing
  entries. Do not submit the same keys from two requests at the same time.
- `get_bulk_status` returns `queued`, `running`, `completed`,
  `completed_with_errors`, or `failed`, with an `updated_at` Unix timestamp. A
  `running` job whose timestamp stops changing has lost its worker.
- `validate_entry` lists fields the user may not read in `not_checked` instead of
  reporting whether their value exists.

### Large sites

`bench migrate` and installation create indexes on the links, type, series, and dates
of entries. On PostgreSQL they also create text indexes for partial searches, which need
the `pg_trgm` extension that ships with PostgreSQL. If the site's database user may not
enable it, migration prints a message and continues. Then run this once as a database
administrator, in the site's database, and migrate again:

```sql
CREATE EXTENSION pg_trgm;
```

A database user that may not run DDL does not fail the migration: each index is created in its
own transaction, a failure is written to the Error Log with the database's own message, and the
migration prints the statements to hand to an administrator. The indexes can be checked or
completed at any time:

```bash
bench --site <site> execute datavault.search.indexes.ensure_search_indexes
bench --site <site> execute datavault.checks.verify_install
```

- The text index on passwords holds fragments of them in plain text, in the same
  database as the passwords themselves. The password field is not changed.
- MariaDB has no comparable text index. A partial search there reads all values of the
  searched fields, though no longer all entries. With 1,000,000 entries a search in all
  fields took 2 to 4 seconds, and about 7 with 8 simultaneous users. Searching in one
  field, such as `email:name`, took 0.2 seconds, and `exact` or `prefix` about 0.01. See
  [Performance](docs/DATABASES.md#performance) before choosing a database.
- Terms of one or two characters cannot use the text indexes.
- The indexes take space: about 770 MB for 1,000,000 entries on PostgreSQL, out of a
  1.8 GB database. Creating them took about 35 seconds there, and saving is blocked
  during that time, so migrate outside working hours. On MariaDB it took 40 seconds, and
  saving continued.
- Many simultaneous searches need enough web workers (`gunicorn_workers`) and database
  connections. Each running search occupies one of both.

### Known security limits

Passwords are stored and shown as plain text by design. The **Password Datavault**
`password` field and its definition are fixed and must not be changed. The
following improvements were left out because they need a change to that field:

| Not changed | Consequence | Would require |
| --- | --- | --- |
| Encryption, hashing, or masking | Anyone who can read the table, a backup, or the record can read the password. | A different field type or stored format |
| `in_global_search` | Frappe can copy passwords into its global search table. Results still respect read permission. | Clearing the flag |
| `in_preview`, `in_list_view`, `in_filter`, and `search_fields` | Passwords appear in previews, lists, and filters for permitted users. | Changing the flags |
| Column collation and unique index | On MariaDB, `Hunter2` and `hunter2` cannot both be stored. The second is refused with an explanation. | A case-sensitive column |

These copies are made by Frappe, not by the field. They remain because removing
them would also remove a Frappe feature:

- **Deleted Document** keeps the full text of a deleted password so that it can be
  restored. See [Cleaning up stored text](#cleaning-up-stored-text).
- **Error Log** can include the request data of an API call that crashes. Restrict
  access to it and set a retention period.
- **PostgreSQL's own log** contains the full text of a failed statement, including the
  value being saved. Set `log_min_error_statement = panic` in `postgresql.conf` to
  keep statements out of it. Bench's web and worker logs do not contain the value.

Bulk jobs are encrypted while queued, so their values do not reach Redis, worker
logs, or the Error Log. To limit exposure, restrict the **Password Datavault**
role permissions, use HTTPS, and encrypt database backups and disks.

### Cleaning up stored text

Changing or deleting an Entry leaves its value records in place, because other
entries can share them. Two commands remove text that is no longer needed. Both only
report counts until `dry_run` is `False`, and neither prints a value. Take a backup
first: what they remove cannot be restored without one.

```bash
# Value records that nothing links to, unchanged for at least 7 days
bench --site <site> set-maintenance-mode on
bench --site <site> execute datavault.maintenance.delete_unused_values
bench --site <site> execute datavault.maintenance.delete_unused_values --kwargs "{'dry_run': False}"
bench --site <site> set-maintenance-mode off

# Deleted Document copies of Datavault records older than 30 days
bench --site <site> execute datavault.maintenance.purge_deleted_records --kwargs "{'older_than_days': 30}"
bench --site <site> execute datavault.maintenance.purge_deleted_records --kwargs "{'older_than_days': 30, 'dry_run': False}"
```

Nothing runs on a schedule, so no data disappears without a decision. For automatic
removal, add **Deleted Document** to **Log Settings**; that applies to every DocType.

To restore an Entry whose value records were deleted as well, restore those from
Deleted Document first. They get their old names back, and the Entry then finds them.

### Repairing entries damaged by older versions

Older versions stored the password record's internal ID as the password when an Entry
was duplicated, or restored after deletion. This command lists the affected entries
and, with `dry_run` set to `False`, links them to the original password again:

```bash
bench --site <site> execute datavault.maintenance.repair_duplicated_entries
bench --site <site> execute datavault.maintenance.repair_duplicated_entries --kwargs "{'dry_run': False}"
```

### Upgrading

This version changes no DocType or column. The migrate below creates the standard documents
and the search indexes, so run it in a quiet moment: PostgreSQL blocks writes to a table while
its index is built. The previous version can be reinstalled without converting data back and
ignores the indexes.

1. Back up the site: `bench --site <site> backup --with-files`.
2. Let queued bulk jobs finish, or keep them: older queued jobs still run.
3. Change scripts that call the API with GET to POST; see the API notes.
4. Update the app with the commands under
   [Translation](#translation) for an existing checkout.
5. **Run `bench --site <site> migrate`.** This is the step that creates the documents listed
   under [Installation](#installation): the number cards, the charts, the Vault Dashboard and
   the Studio app at `/vault`. Without it they do not exist, and the dashboard answers "No
   dashboard named Datavault Overview". Index creation inside this migrate is reported, not
   fatal: a user without DDL rights gets the statements instead of a failed upgrade.
6. Run `bench build --app datavault`, then `bench restart`. The workers must restart too,
   because they run the bulk jobs and they hold the built pages.
7. Run `bench --site <site> execute datavault.checks.verify_install` and expect `ok` in the
   report.
8. Run the repair command above without `dry_run` to see whether entries are affected.

To go back, check out the previous version, run `bench build --app datavault` and
`bench restart`. Data written in the meantime stays readable. CSV files exported by
this version should be imported by this version: a value that itself starts with an
apostrophe and a formula sign, such as `'=x`, is now written as `''=x`.

### Contributing

This app uses `pre-commit` for code formatting and linting. Please [install pre-commit](https://pre-commit.com/#installation) and enable it for this repository:

```bash
cd apps/datavault
pre-commit install
```

Pre-commit is configured to use the following tools for checking and formatting your code:

- ruff
- eslint
- prettier
- pyupgrade

### Tests

The tests that use stubs need no bench:

```bash
pip install pytest pytest-cov openpyxl xlrd jinja2
python -m pytest datavault/tests --cov=datavault --cov-fail-under=74
node --test datavault/tests/js/*.test.mjs
python3 scripts/build_arabic_catalog.py --check   # the runtime catalogue matches the PO
python3 scripts/export_benchmark.py              # what an export costs at the 10,000-row ceiling
```

The 74% floor is what these stub tests reach today; CI fails below it, so a module that stops
being covered at all cannot arrive unnoticed.

The integration tests need a Frappe v16 site:

```bash
bench --site <test-site> set-config allow_tests true
bench --site <test-site> run-tests --app datavault
```

Some of them commit, so use a site without real data. The browser tests drive the
Desk of a running test site:

```bash
npm install --no-save playwright && npx playwright install chromium
DATAVAULT_URL=http://<test-site>:8000 node --test datavault/tests/browser/*.test.mjs
```

### CI

This app can use GitHub Actions for CI. The following workflows are configured:

- CI: Runs on every pull request and every push to `main`. One job runs the
  stub-based Python tests and the JavaScript tests without Frappe; the
  others install the app on Frappe `version-16` with MariaDB 11.8, 11.4, and 10.11 and
  PostgreSQL 18, 16, and 14. Each runs all bench tests, then an upgrade from an earlier
  version, backup, restore, uninstallation, and reinstallation. The newest version of
  each database also runs the browser tests and reports search times for 100,000 entries.
  **Database compatibility** passes only if all of them do. Make it a required status
  check for `main` in the GitHub settings to block merging otherwise.
- Linters: Runs [Frappe Semgrep Rules](https://github.com/frappe/semgrep-rules) and [pip-audit](https://pypi.org/project/pip-audit/) on every pull request.


### License

mit
