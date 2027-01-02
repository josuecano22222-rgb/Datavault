# Database import: review of 2.1.1 and the operations runbook

Two things in one place: what a review of the released import feature (2.1.1) found, and
the commands to install, test, run, watch, and stop a whole-database import.

Review target: `main` at `v2.1.1` (`f61c2d3`). Everything below was checked against the
code in this repository, its test suite, and the CI runs on GitHub — not against the
documentation alone.

---

## Part 1 — Review

### 1.1 What the feature is

| File | Lines | Role |
| --- | --- | --- |
| `datavault/db_import_contract.py` | 160 | Frappe-free artifact contract: table, columns, format marker, row projection |
| `datavault/db_import.py` | 1455 | Read-only artifact reader, import runner, job status/control, whitelisted API |
| `datavault/public/js/datavault_import/progress_model.js` | 269 | Pure formatting/ETA/controls rules, unit tested with `node --test` |
| `datavault/public/js/datavault_import/DatavaultImport.vue` | 1209 | The Desk page (Vue, in Frappe's native Page shell) |
| `datavault/public/js/datavault_import.bundle.js` | 29 | Mounts the page, publishes `frappe.ui.setupDatavaultImport` |
| `datavault/datavault/page/datavault_import/*` | 65 | Page record (System Manager) and its lazy-loading shell |
| `datavault/tests/test_db_import.py` | 1297 | 49 stub tests + 9 bench-only integration tests |

Flow: SQLite artifact → read-only reader (row_id order) → `row_to_import` → the existing
`DatavaultEntryImportProvider.import_row` → one commit per batch.

State machine: `queued → running → (paused | cancelled | failed | completed | completed_with_errors)`,
with `paused → queued` on resume and `failed → queued` on resume.

### 1.2 What is guaranteed, and what enforces it

| Guarantee | Enforced by | Tested by |
| --- | --- | --- |
| No schema change: no DocType, field, or patch | nothing new is defined; the runner only calls the provider | `git status` has no `doctype/*/*.json`; CI's upgrade job |
| Every row is created, updated, or reported failed | `_import_batch` counts each row; a failure is recorded, not raised | `test_import_creates_every_row_and_commits_once_per_batch`, bench `test_import_creates_every_row` |
| A bad row never stops the batch | savepoint per row, rollback to it, continue | `test_a_bad_row_does_not_stop_the_batch`, bench `test_bad_row_is_isolated` |
| `upsert` re-run creates no duplicates | the provider's own update lookup | `test_upsert_reuses_the_entry_id_and_never_duplicates`, bench `test_upsert_rerun_does_not_create_duplicates` |
| `dry_run` writes nothing and commits nothing | `_plan_row` uses `frappe.get_list` only; `_run_batch` plans instead of writing | `test_dry_run_writes_nothing`, bench `test_dry_run_changes_nothing` |
| No stored value in an error or a log | `_safe_error` (validation text or class name only), `row_reference` (provenance only) | `test_a_failing_row_reports_no_stored_value`, `test_the_log_never_quotes_a_stored_value` |
| Pause is graceful: rows in flight are committed | `_checkpoint` flushes before stopping; `last_row_id` recorded | `test_pause_commits_the_rows_in_flight_and_resume_continues` |
| A cancelled import cannot run later | `_import_artifact` returns early on a finished state | `test_cancel_before_the_worker_starts_marks_the_job_cancelled` |
| One user cannot read or steer another user's job | the cache key contains the session user | `test_another_user_cannot_read_a_job` |
| Elapsed time is working time | the clock stops on pause (`_stop_clock`) | `test_elapsed_time_excludes_the_pause` |
| A silent worker is visible | heartbeat + `is_stale` after 180 s | `test_a_running_job_without_a_heartbeat_is_stale` |
| The artifact is never modified | `mode=ro` URI and `PRAGMA query_only = ON` | reader opens every fixture read-only |
| Only constants reach the SQL string | column list from the contract; row ids bound as parameters | `ruff` S608/nosemgrep review, `_row_filter` |
| The contract matches its producer | DDL copied verbatim from `record_parser`'s `src/organize.rs` | `ProducerArtifactTests` (7 tests) |

### 1.3 Findings

Three defects and one coverage gap were found in 2.1.1. All four are fixed in **2.1.2**,
each with a test.

| # | Severity | Finding | Fix |
| --- | --- | --- | --- |
| 1 | **High** — data left unimported | A job started with `limit` and paused **twice** could not be resumed: it answered *"This import reached its row limit"* while rows of its cap were still unimported. `_import_artifact` wrote the session's remaining limit back into `status["row_limit"]`, so each resume shrank the job's cap. Reproduced: 10 rows, `limit=6`, `batch_size=2`, pause after 2 rows, resume, pause after 4 rows, resume → refused with 2 rows owed. | The cap belongs to the job and is set once; the session's limit is a parameter (`_remaining_limit`). Regression test: `test_a_row_limited_job_keeps_its_cap_across_two_pauses`. |
| 2 | Low — misleading message | A **locked** artifact (a copy still in flight, a busy share) reported *"The artifact is not a readable SQLite database"*, sending the operator after the wrong problem. | `_artifact_error` distinguishes `locked`/`busy` from unreadable. Test: `test_the_artifact_error_says_when_the_file_is_busy`. |
| 3 | Low | `set_database_import_pacing` accepted a finished job, storing a pace nothing would use. | Refused for `completed`, `completed_with_errors`, and `cancelled`. Test: `test_pacing_is_refused_on_a_finished_job`. |
| 4 | Coverage gap | Nothing opened the **page itself**: `bench build`, the bundle, and the render were unverified on a real site. | Browser test `the database import page opens without errors` (`datavault/tests/browser/desk.test.mjs`), which runs in CI on MariaDB 11.8 and PostgreSQL 18. |

### 1.4 Limitations that are deliberate, not defects

1. **A job belongs to the user who started it.** The cache key contains the session user,
   so a job started from the command line (`bench execute`, i.e. Administrator) does not
   appear on a System Manager's page, and the reverse. Read or steer it as the same user:
   `bench --site <site> execute … --kwargs …`, or start it from the page. This is what
   makes "one user cannot read another user's import" true.
2. **`resume` while a pause is still pending answers "This import is still running".**
   Pause is asynchronous by design — the worker stops at its next checkpoint. Wait for
   `state: paused` (the page shows *"Pausing after the rows in flight are saved…"*), then
   resume. Resuming a job that is genuinely running is refused rather than queued twice.
3. **Failure detail is capped**: 200 failures per job in `failures`, 900 row ids kept for
   retry. `failed` always holds the true count. The per-reason counts in `failure_reasons`
   cover **every** failed row, so a run with 1,107,666 rows and 69 failures reads correctly
   from 20 reason chips; only the row-by-row list is truncated (§2.11).
4. **`total` is fixed at the first session.** After the 24-hour status expiry, a resume
   recounts from its own start, so the percentage restarts from that point.
5. **Staleness is a constant** (180 s), not a site setting; a very slow first row (huge
   value, slow disk) can look stale. The message tells the operator to pause or resume.
   With lanes, the supervisor publishes for the whole job, so the heartbeat follows the
   slowest lane rather than any single one.
6. **Two jobs may read the same artifact at once.** Nothing locks the file. With
   `import_type=upsert` that is safe; with `insert`, the second job reports the duplicates
   as failures. Do not start the same artifact twice.
7. **Two lanes may race for one value.** The row is retried once in place (§2.13); what
   survives that is a failed row, retryable once the lanes finish. This is why the
   default lane ceiling is 8 and not 16.
8. **Lanes are threads inside one worker process**, not extra workers. They need a real
   Frappe to give each lane its own connection, and they are switched off under
   `bench run-tests`: the test runner keeps one connection's transaction, so a second
   connection waits on its own process's locks and dies of `LOCK_WAIT_TIMEOUT`. Where
   they cannot run — a test run, a source-only harness — the slices run one after another
   in one connection: slower, never wrong. CI therefore verifies the slices, the
   counters, and the resume end to end on a real site, and the threads themselves only in
   the source harness. Try lanes on a bounded run (`limit`) before trusting them with a
   million rows.
7. **Polling, not realtime.** The page asks for the status every 1.2 s. One operator costs
   nothing; it also means the page works with no websocket worker.
8. **`import_skipped` records are never imported.** They are records the organizer could
   not turn into a row (no password, or no email/username/phone); the page reports them by
   reason so they are not silently lost.

### 1.5 Evidence

Local, in this repository (no bench available here):

```
python3 -m unittest datavault.tests.test_db_import   → Ran 73 tests … OK (skipped=9)
python3 -m unittest datavault.tests.test_import_capacity → Ran 19 tests … OK
pytest datavault/tests -q                            → 253 passed, 98 skipped, 189 subtests
node --test datavault/tests/js/*.test.mjs            → 37 pass, 0 fail
ruff check datavault/ ; ruff format --check          → clean (99 files)
prettier 2.7.1 / eslint 8.44                         → clean
@vue/compiler-sfc 3.5.48 + jsdom mount               → page renders; lanes, capacity, failures,
                                                       pause/pacing/check/CSV all call the API
```

The counts above are this branch (2.2.0). The 2.1.1 review that follows was the state of the
code at `v2.1.1`; the 1.4 limitations and 2.x sections below describe the current release.

On GitHub Actions, on a real bench with six databases:

| Release | Run | Result |
| --- | --- | --- |
| `v2.1.0` (`59b48b0`) | [CI](https://github.com/josuecano22222-rgb/Datavault/actions/runs/52021937711) | **success** — MariaDB 10.11/11.4/11.8, PostgreSQL 14/16/18, including the 9 bench import tests |
| `v2.1.1` (`f61c2d3`) | [CI](https://github.com/josuecano22222-rgb/Datavault/actions/runs/52022878253) | **success** — same matrix, plus browser tests on MariaDB 11.8 and PostgreSQL 18 |

Compatibility with the producer
([`record_parser`](https://github.com/RussellTCrivello/record_parser)), from its
`src/organize.rs`: the table, the 15 columns and their order, `row_id INTEGER PRIMARY KEY`,
`source_record_id INTEGER NOT NULL`, `TEXT NOT NULL DEFAULT ''` elsewhere, blank
`entry_id`/`naming_series`, a derived-or-blank `type`, and verbatim values all match the
contract; the two audit tables are now read, and the `frappe_import/1` marker is checked.

---

## Part 2 — Runbook

Placeholders: `<site>` is the bench site, `<artifact>` the SQLite file produced by the
organizer, `<job>` a job id from a status response. Run bench commands from the
`frappe-bench` directory.

### 2.1 Prerequisites

```bash
# A bench with Frappe v16 and a site (skip what you already have).
pip install frappe-bench
bench init --frappe-branch version-16 frappe-bench
cd frappe-bench
bench new-site <site> --db-type mariadb --db-root-password root --admin-password admin
```

The site database must be **MariaDB or PostgreSQL**; a Frappe site cannot run on SQLite
(`docs/DATABASES.md`).

### 2.2 Install or update the app

```bash
cd frappe-bench
bench get-app datavault https://github.com/josuecano22222-rgb/Datavault   # first time
# or, for an existing checkout:
cd apps/datavault && git fetch --tags && git checkout v2.2.0 && cd ../..

bench --site <site> install-app datavault        # first time
bench --site <site> migrate                       # after an update: registers the new page
bench build                                       # REQUIRED: builds datavault_import.bundle.js
bench --site <site> clear-cache
```

`bench build` is not optional for the page: the page shell loads
`datavault_import.bundle.js` lazily, and without it the page shows "could not be loaded".

### 2.3 Run the test suites

```bash
# Source-only tests (they replace Frappe with stubs, and skip themselves when Frappe is
# installed, so run them outside a bench environment):
cd apps/datavault
python3 -m venv /tmp/venv && /tmp/venv/bin/pip install pytest openpyxl xlrd jinja2
/tmp/venv/bin/python -m pytest datavault/tests -q
node --test datavault/tests/js/*.test.mjs

# Real site: the 9 bench-only integration tests, which the source run skips.
cd ../..
bench --site <site> set-config allow_tests true
bench --site <site> run-tests --app datavault
# Only the import module:
bench --site <site> run-tests --app datavault --module datavault.tests.test_db_import

# Browser (Playwright, needs a served site):
bench --site <site> execute frappe.db.set_value \
  --args "['Installed Application', {'app_name': 'frappe'}, 'is_setup_complete', 1]"
bench --site <site> serve --port 8000 --noreload &
npm install --no-save --prefix /tmp/pw playwright@1.56.1
PLAYWRIGHT_MODULE=/tmp/pw/node_modules/playwright \
DATAVAULT_URL=http://127.0.0.1:8000 DATAVAULT_USER=Administrator DATAVAULT_PASSWORD=admin \
  node --test apps/datavault/datavault/tests/browser/*.test.mjs

# Lint and format (the repository pins ruff 0.14.10):
/tmp/venv/bin/pip install "ruff==0.14.10"
/tmp/venv/bin/ruff check datavault/ && /tmp/venv/bin/ruff format --check datavault/
```

Expected: `220 passed, 97 skipped` for the source run (the skip set depends on which
optional libraries are installed), `30 pass` for the JS suites, and no failures on the
site.

### 2.4 Produce and inspect the artifact

On the machine that holds the vault (the organizer is a separate Rust tool):

```powershell
# Windows PowerShell, from the record_parser checkout
cargo build --release
.\target\release\datavault.exe organize --vault .\vault.sqlite --output .\import.sqlite
```

```bash
# Inspect the file with plain SQLite before the app sees it.
sqlite3 import.sqlite "SELECT COUNT(*) FROM frappe_import;"
sqlite3 import.sqlite "SELECT key, value FROM organize_summary ORDER BY key;"
sqlite3 import.sqlite "SELECT reason, COUNT(*) FROM import_skipped GROUP BY reason;"
sqlite3 import.sqlite "SELECT row_id, type, email_address, username, phone FROM frappe_import LIMIT 5;"
```

Copy it to the server, where the app can read it. The path is resolved **on the server**;
the browser never uploads the file. An absolute path, a path relative to the bench's `sites/`
directory, a `~`, and one layer of surrounding quotes are all accepted — a path copied out of a
shell command still names the file it quotes, and a directory is refused as a directory rather
than as a missing file.

```bash
scp import.sqlite <user>@<server>:/home/frappe/artifacts/import.sqlite
chmod 640 /home/frappe/artifacts/import.sqlite && chown frappe:frappe /home/frappe/artifacts/import.sqlite
```

### 2.5 Describe the artifact from the app

```bash
bench --site <site> execute datavault.db_import.inspect_database_api \
  --kwargs "{'source_path': '/home/frappe/artifacts/import.sqlite'}"
```

The answer holds `rows`, `first_row_id`, `last_row_id`, `columns`, `format`
(`frappe_import/1`), the organizer's `summary`, `skipped` (total and per reason), and a
`preview` with the provider's own validation warnings. Nothing in it is a stored value.

On the Desk page this is the **Check artifact** button, which prints the same in one line
(`12,500 rows · 3 skipped · frappe_import/1`).

### 2.6 Dry run

```bash
bench --site <site> execute datavault.db_import.import_database \
  --kwargs "{'source_path': '/home/frappe/artifacts/import.sqlite', 'import_type': 'insert', 'limit': 500, 'dry_run': True}"
```

Reads 500 rows, reports what each would do, inserts nothing, and commits nothing. Repeat
with `'import_type': 'upsert'` to see how many rows would update instead of insert.

### 2.7 First real run, then the whole file

```bash
# 500 rows first, to prove the shape end to end.
bench --site <site> execute datavault.db_import.import_database \
  --kwargs "{'source_path': '/home/frappe/artifacts/import.sqlite', 'import_type': 'insert', 'limit': 500, 'batch_size': 100}"

# Then the rest: resume after the last committed row id printed by the run above.
bench --site <site> execute datavault.db_import.import_database \
  --kwargs "{'source_path': '/home/frappe/artifacts/import.sqlite', 'import_type': 'insert', 'start_after': 500}"
```

`import_type` is `insert`, `update`, or `upsert` (the Desk labels *Insert New Records*,
*Update Existing Records*, *Insert or Update Records* also work). For a large file, put it
on the queue and watch it from the page:

```bash
# A worker for the long queue must be running, or the job will sit in `queued`.
bench --site <site> worker --queue long --queue default &

bench --site <site> execute datavault.db_import.import_database \
  --kwargs "{'source_path': '/home/frappe/artifacts/import.sqlite', 'import_type': 'upsert', 'background': True, 'batch_size': 500, 'rows_per_second': 200}"
```

Optional keyword arguments: `batch_size` (500 default, 5000 max), `limit` (0 = all),
`start_after` (resume point), `dry_run` (`False`), `background` (`False`), `rows_per_second`
(0 = no ceiling).

### 2.8 Watch it

```bash
# The whole status of one job.
bench --site <site> execute datavault.db_import.get_database_import_status \
  --kwargs "{'job_id': '<job>'}"

# The current user's newest 20 jobs.
bench --site <site> execute datavault.db_import.list_database_import_jobs
```

What to read in it: `state`, `processed`/`total`/`remaining`/`percent`,
`elapsed_seconds` (working time only — it stops while paused), `rows_per_second`,
`eta_seconds`, `created`/`updated`/`failed`, `last_row_id` (the resume point),
`is_stale` (the worker has not reported for 180 s), `pause_requested`,
`cancel_requested`, and `failures` (row id, provenance, value-free message).

In the Desk: **Datavault Import** in the sidebar (or `/desk/datavault-import`). It polls
about once a second and shows the progress bar, a ticking clock, time left, speed, the
counters, the failed rows, and the recent imports of the current user.

From the API (all of these take the session cookie/API key of the user who started the
job; the control endpoints require `POST`):

```bash
curl -X POST https://<host>/api/method/datavault.db_import.get_database_import_status \
  -H "Authorization: token <key>:<secret>" -d "job_id=<job>"
```

### 2.9 Control it

```bash
# Graceful pause: commits the rows in flight, records last_row_id, reports `paused`.
bench --site <site> execute datavault.db_import.pause_database_import --kwargs "{'job_id': '<job>'}"

# Continue from the last committed row.
bench --site <site> execute datavault.db_import.resume_database_import --kwargs "{'job_id': '<job>'}"

# Stop for good; a cancelled job cannot be resumed.
bench --site <site> execute datavault.db_import.cancel_database_import --kwargs "{'job_id': '<job>'}"

# Import only the rows this job reported as failed (a new job, linked by `retry_of`).
bench --site <site> execute datavault.db_import.retry_failed_database_import --kwargs "{'job_id': '<job>'}"

# Hold 150 rows per second, change it, or clear it with 0.
bench --site <site> execute datavault.db_import.set_database_import_pacing \
  --kwargs "{'job_id': '<job>', 'rows_per_second': 150}"
```

`pause` and `cancel` take effect at the next checkpoint: a batch boundary (500 rows by
default) or every 100 rows while a pace is set. Wait for `paused` before resuming, and use
`start_after` from `last_row_id` if you would rather resume by hand.

### 2.10 Verify the import

```bash
# How many entries the site holds now.
bench --site <site> mariadb --execute "SELECT COUNT(*) FROM \`tabDatavault Entry\`;"

# The rows the job says it failed, as ids the artifact can be checked against.
bench --site <site> execute datavault.db_import.get_database_import_status --kwargs "{'job_id': '<job>'}" \
  | python3 -c "import json,sys; s=json.load(sys.stdin); print(s['failed'], 'failed of', s['total']); print(s['failures'][:5])"
```

Then in the Desk: **All Entries** for the newest rows, **Datavault Search** to find a few
values, and **Export** for a spot check. Re-running the same artifact with
`'import_type': 'upsert'` must update, not duplicate — check the entry count is unchanged.

### 2.11 Reading the failed rows

A whole-database import of a real export fails on a few dozen rows out of a million, and
almost all of them fail for one reason. The page reports them as **counted reasons**, not
as a wall of identical lines:

```
Failed rows                    69 of 69 failed rows listed          [ Download CSV ]
[ 62 × A URL that differs only in letter case, accents, or trailing… ]
[  7 × A Password that differs only in letter case, accents, or tra… ]
```

Each chip is a reason with how many rows it accounts for; the chip filters the table below
it, and **Download CSV** writes every listed row (`row_id, entry, source_record_id,
source_path, source_line, reason`) for a spreadsheet or a bug report. Reasons are counted
for every failed row (`failed` is the true total), while the *detail* stays capped at 200
rows — the CSV can therefore hold fewer rows than the chips count. At most 20 distinct
reasons are listed and the rest are summed into **Other reasons**; the same counts are in
the API:

```bash
bench --site <site> execute datavault.db_import.get_database_import_status --kwargs "{'job_id': '<job>'}" \
  | python3 -c "import json,sys; s=json.load(sys.stdin); print(s['failed'], 'failed'); [print(f\"{r['count']:>6} × {r['reason']}\") for r in s['failure_reasons']]"
```

#### The one reason that dominates a real run

```
A URL that differs only in letter case, accents, or trailing spaces already exists.
The new value was not saved because it cannot be stored separately.
```

This is **not an import defect and not data loss**. MariaDB compares text columns with a
case- and accent-insensitive collation that also pads trailing spaces, so `Example.com`,
`example.com` and `example.com ` are the *same* index key in `tabDatavault Entry`. The
app's own validator refuses the second one on purpose: the field has a unique index, and
storing the variant would either fail at the database or silently overwrite the first
value. The import reports the refusal per row and carries on. On PostgreSQL, which is
case-sensitive here, both values are stored and no row fails.

So the 69 failures mean: *the export holds 69 values that the vault can only keep once.*
The organizer kept both spellings; the site keeps the one that arrived first.

To see them, widen the CSV to the entries the rows would have collided with:

```bash
# Every failed row with the reason it failed, from the artifact, next to the stored value.
bench --site <site> execute datavault.db_import.get_database_import_status --kwargs "{'job_id': '<job>'}" \
  | python3 -c "import json,sys; s=json.load(sys.stdin); [print(r['row_id'], r['source_record_id'], r['reason'][:40]) for r in s['failures']]"

# The stored entries whose URL matches case-insensitively — the ones the failed rows duplicated.
bench --site <site> mariadb --execute "SELECT name, url, modified FROM \`tabDatavault Entry\` WHERE url IN ('example.com','EXAMPLE.COM');"

# Is a given failed row really a duplicate? Ask SQLite what it holds.
sqlite3 <artifact> "SELECT row_id, url FROM frappe_import WHERE row_id IN (256, 1563);"
```

Decide once, for the whole batch, and record the decision:

1. **Keep the first spelling (the default).** Nothing to do. The rows are duplicates of
   values already in the vault; the counts in the page are the audit trail.
2. **Prefer the later spelling.** Update the surviving entry by hand (or with a short
   `bench console` loop over the CSV), then re-run those rows with
   `retry_failed_database_import` — they will succeed once the value differs.
3. **Keep both.** Not possible on MariaDB with the current unique index: that is the
   schema, not the importer. It would need a schema change to drop the uniqueness of the
   value index, which this app does not ship.

Trailing spaces, accents (`é`/`e`), and case are all the same family. If the reason names
a field that is *not* URL/Password — a second distinct reason in the chips — treat it as a
separate finding and read it row by row; a genuine data problem does not usually repeat
exactly.

After a retry, compare: `failed` on the new job should be the number of rows that are
still unrepresentable, and the entry count should not have moved.

### 2.12 Where a row's time goes, and what 2.6 changed

Lanes are not the only lever, and they are not the first one. A row used to cost, in queries:

| per row, before 2.6 | queries |
| --- | --- |
| find the Entry the row refers to (`get_list` over the identifying fields) | 1–4 |
| resolve each value to a specialised record (4 values is a normal row) | 4 |
| write the Entry and its links | 1–5 |
| read the whole Entry back — twice: once inside `_save_entry`, once for the provider's return | 2 |

Thirty-odd round-trips per row, and the artifact repeats the same few thousand values across
millions of rows, so most of that work asked the same questions again. Three changes in 2.6 remove
them:

- **A lane remembers what it found.** Each lane (or an inline import) opens a lookup cache: a value it
  has already resolved to a record is answered from memory, for as long as the lane runs. Measured on
  this checkout with the value lookup stubbed over 20,000 rows and 500 distinct values — the shape of
  a real artifact: **20,000 lookups → 500 queries**, 109 ms → 43 ms, with 19,500 lookups answered
  from memory. In production each of those was a round-trip, so the saving is larger than the stub's
  milliseconds suggest.
- **The import asks for the name, not the document.** `_save_entry(full=False)` returns the record's
  name and type without re-reading the whole Entry and every link it points at, and the provider
  returns a handle that loads the document only if something actually looks at it.
- **A failed match is remembered too, until the next write.** A row that cannot be matched costs two
  joined queries and then fails; when the next row has the same identifying values, the answer is
  already known — and it is retracted the moment the import writes anything, which is the only thing
  that could change it.

The cache is **lane-local and import-local**: no other request can read an answer from it, a miss is
never remembered (another lane may be creating that value right now), and it is closed when the lane
ends. The job's closing log line says what it saved:

```
Datavault import job 5464cb6b: lookups answered from memory 19500, asked of the database 500
```

**2.6.1 adds two more**, both invisible to the rows:

- **One query per field per batch.** Before a batch's first row is written, its values are resolved
  with a single `IN (…)` per field — a batch of five hundred rows repeats a few hundred values — and
  the per-row lookup then finds the answer in the cache. The prefetch decides nothing: it applies the
  same exact-match rule as the single lookup, leaves an ambiguous value to the per-row path (which
  knows how to report it), and if it cannot run at all the import is exactly as correct as before.
- **One savepoint per batch, not per row.** The batch re-takes a savepoint of the same name before
  each row, so a failing row still costs only a `ROLLBACK TO`, and no `RELEASE` round trip is paid for
  the rows that succeeded — the commit at the end of the batch frees them all.

To see what a real run actually saves, the lane's closing log line is the measure:

```
Datavault import job 5464cb6b: lookups answered from memory 19500, asked of the database 500
```

**Why not one multi-row `INSERT` per batch?** Because an Entry is a document, and the write is what
enforces the vault's own promises: naming series, the type/value links, value permissions, the
uniqueness rules, `on_update` side effects. Writing the table rows directly would be faster and would
silently skip all of it, including the permission check on a password. What can be removed is the
*repeated* work around the document write — and that is what the cache, the prefetch, the light save,
and the batched savepoint do. Beyond that, more rows per second means more lanes (below), or a
different ingestion shape (a staging table imported by a job that owns the schema), not a faster
document.

### 2.13 Tuning the import: lanes, pacing, and batch size

The import is one row at a time through the provider — a lookup, the entry, its value
links, a savepoint — so a single lane is bounded by what one CPU and one connection can
push through Python in a second. On a real run that was **24 rows/s** — 10h 15m for a little over a
million rows ($2.12 explains where the milliseconds went, and what 2.6.1 took back). Lanes are the
multiplier after that: more of the same work, at the same time.

A **lane** is one thread with its own database connection, importing its own contiguous
slice of the artifact. Four lanes on a four-core box with four spare connections is
close to four times the rows per second, because nothing is shared except the status
counters (which are written under one lock).

#### How many?

```bash
# What this server can carry, and the reason for each ceiling.
bench --site <site> execute datavault.db_import.get_database_import_capacity
```

```
{'cpu_cores': 8, 'memory_available_mb': 12288,
 'database': {'engine': 'mariadb', 'limit': 151, 'in_use': 128, 'free': 23},
 'plan': {'lanes': 8, 'auto': True, 'suggested': 8, 'ceiling': 8, 'binding': 'ceiling',
          'reasons': ['8 lanes, capped by the 8-lane ceiling'],
          'limits': [{'name': 'cpu', 'lanes': 8, 'reason': '8 CPU cores'},
                     {'name': 'memory', 'lanes': 64, 'reason': '12288 MB free, 192 MB per lane'},
                     {'name': 'connections', 'lanes': 19, 'reason': '23 of 151 database connections free, 4 kept in reserve'},
                     {'name': 'ceiling', 'lanes': 8, 'reason': 'the 8-lane ceiling'}]}}
```

Four ceilings apply and the smallest wins: **cores** (the work is CPU-bound in Python),
**memory** (192 MB per lane, for the batch in flight), **database connections** (one per
lane, with four kept back for the web workers and the scheduler), and a **default ceiling
of 8** because lanes contend on the same value documents. The hard maximum is 16. Leave
`worker_lanes` at 0 and this plan is used; the decision is recorded with the job, so the
page and `get_database_import_status` say *why* it picked that number.

```bash
# Start wide, deliberately, in the background.
bench --site <site> execute datavault.db_import.import_database --kwargs \
  "{'source_path': '<artifact>', 'import_type': 'upsert', 'worker_lanes': 6, 'background': True}"

# Same thing from the page: the Worker lanes field, or the lanes control on a paused job.
bench --site <site> execute datavault.db_import.set_database_import_lanes --kwargs \
  "{'job_id': '<job>', 'worker_lanes': 6}"
```

Lanes cannot be changed while a job is *running* — a running process cannot grow threads
it did not start with. Pause it, set the lanes, resume; the slices are kept, so a resume
with more lanes simply hands more of them out at once and no row is visited twice.

#### What a wide import costs, and where it stops scaling

| Resource | Cost per lane | What to do when it binds |
| --- | --- | --- |
| Database connections | 1, held for the whole job | raise `max_connections`, or lower the lane count; the plan already reserves four |
| CPU | about one core, busy | more lanes only add context switching past the core count |
| Memory | ~192 MB per lane | lower the lane count on a small container |
| Row locks | lanes collide on the same value documents | past ~8 lanes the deadlock retry costs more than the extra lane adds |
| Naming series | `tabSeries` is one hot row that Frappe locks until the lane's batch commits | keep batches modest (500) and lanes at 4 on a series-named DocType; this is usually the real ceiling, not the cores |

Two lanes can also reach the same **value** at the same time: both look it up, neither
sees the other's uncommitted row, and one of them is refused by the unique index. That is
not a defect and not a lost row — the losing row is retried once with the other lane's
commit visible, which makes it the update it should have been. A row that still loses
(and every row of an `insert` import, which must refuse duplicates) is reported as a failed
row like any other; `retry_failed_database_import` after the lanes finish clears them.

The import also leaves **four connections free** on purpose. A site that runs out of
connections shows exactly the error your operator saw while a 1.1-million-row import was
running — `Lost connection to server at 'reading authorization packet'` from an unrelated
app's `before_request` hook (`siraj_research` in that traceback), because MariaDB refused
a *new* connection. It is not the import failing: it is the site being asked for more
connections than the server allows while the import holds its own.

#### Pacing across lanes

`rows_per_second` is a ceiling for the **job**, not per lane: the supervisor divides it by
the number of active lanes, so `rows_per_second=100` with four lanes means about 25 rows
per second each. Use it when the database must stay responsive for other traffic; leave it
at 0 to run as fast as the server allows.

#### Batch size

`batch_size` (default 500, max 5000) is the rows per commit *per lane*. Bigger batches
mean fewer commits and less overhead, at the cost of more work lost if the worker dies and
more memory per lane. With lanes, the effective commit rate is `lanes × batch_size`, so
four lanes at 500 commit 2,000 rows at a time — keep the **total** at or below a few
thousand when the database is also serving the site.

#### Measuring what you got

```bash
bench --site <site> execute datavault.db_import.get_database_import_status --kwargs "{'job_id': '<job>'}" \
  | python3 -c "import json,sys; s=json.load(sys.stdin); print(s['rows_per_second'], 'rows/s'); print(s['worker_lanes'], 'lanes'); [print(l['index'], l['state'], l['processed'], '/', l['rows']) for l in s['lanes']]"
```

The page shows the same per lane: one bar per slice, with its own counts, plus the lane a
job was given (`6 lanes, measured` or `6 lanes, chosen`). If one lane lags, the slices are
uneven (a gappy `row_id` space); if all of them are slow, the bottleneck is the database,
not the lane count.

### 2.14 When a worker stops: restarts, hand-over, and taking a job over

A ten-hour import that dies at hour ten has cost ten hours and produced nothing to keep, and that is
what happened to a real 1.2-million-row job: the worker reached its timeout, the status stayed
`running`, two lanes were frozen mid-slice, and every button refused to touch it. Four mechanisms now
stand between a job and that ending.

**A slice that fails is retried from its own cursor.** Each lane imports one slice and records every
committed batch in it. If a batch raises something a row cannot be blamed for — a lost connection, a
deadlock that outlasted the retry, a database error — the lane closes its connection, the slice goes
back with its cursor where it stopped, and the lane (or a replacement) resumes there. A session that
dies outright is replaced the same way, because the supervisor keeps starting lanes while work is
left. Three attempts per slice, and the log says each one:

```
Datavault import job 5464cb6b: slice 6 restarted from row 450378 (attempt 2 of 3) after OperationalError
```

**A slice that cannot be finished fails the job, and names its rows.** After the last attempt the
slice is recorded as unfinished rather than left looking busy, and the job ends `failed` with the
message every operator needs:

```
The import stopped with 2 of 8 slices unfinished (rows 450379-600756, 600757-751134): … .
Everything those slices imported is committed; resuming the job continues from there.
```

Nothing that was committed is lost, and nothing looks like it is still running.

**The worker's own time limit is a backstop, not a decision.** The budget follows the work: six times
what the rows would take at the slowest rate a real server has shown (24 rows/s), never below two
hours, never above two days. A 1.2-million-row artifact gets 48 hours; a small one gets two. Five
minutes before that, the job stops at a committed batch boundary, keeps every lane's cursor, records a
hand-over and queues a fresh worker with **the same job id** — so the page keeps following it and the
limit costs the seconds it takes to start the next worker. The panel shows the budget and when it
hands over, and `handovers` in the status counts how often it has happened:

```json
{"budget_seconds": 172800, "deadline_at": 1767311200, "handovers": 1, "handover_at": 1767308500}
```

**A job whose worker vanished can be taken over.** A worker killed outright — by a restart, by the OOM
killer, by an operator — leaves a job that says `running` and never reports again. After three minutes
without a heartbeat the status says so (`is_stale`), and `resume_database_import` stops refusing:
it takes the slices over from their cursors. `cancel_database_import` finishes the job at once in the
same situation, because there is nobody left to report back. A job that is genuinely running still
refuses both, exactly as before.

### 2.15 Troubleshooting

| Message | Cause | Action |
| --- | --- | --- |
| `The SQLite artifact does not exist: …` | path resolved on the server, not your laptop | copy the file to the server; check the absolute path and the `frappe` user's read permission |
| `The artifact is locked by another process; try again once it is free` | a copy still in flight, or a busy share | wait for the copy to finish, retry |
| `The artifact is not a readable SQLite database` | not a SQLite file, or truncated | re-run `datavault organize`; check with `sqlite3 <artifact> "PRAGMA integrity_check;"` |
| `The artifact is missing columns: …` | older or hand-made file | regenerate with the organizer; the missing names are listed |
| `This artifact is format frappe_import/2; this app reads frappe_import/1` | the organizer is newer than the app | update the app (`git checkout v2.2.0` + `bench migrate`) |
| `The artifact has no frappe_import table` | wrong file | point at the organizer's output, not the vault |
| `This import is still running` on resume | the pause has not landed yet | wait for `paused` |
| `This import has already finished` | completed jobs cannot be resumed or paced | start a new job, or retry the failed rows |
| `This import reached its row limit` | the job's own `limit` is used up | start a new job with `start_after` = `last_row_id` |
| `You do not have permission to create or update Datavault Entry` | the user lacks the `import` right plus `create`/`write` | grant the System Manager role, or use an operator account that has it |
| the job stays `queued` | no worker on the `long` queue | `bench --site <site> worker --queue long` |
| `is_stale: true` | the worker stopped reporting | check `bench doctor` / the worker log; resume if it is gone |
| the page says it could not be loaded | assets were not built | `bench build` (then hard-refresh the browser) |
| `cannot import name '…' from 'datavault.…'` or `No module named 'datavault.…'` | the app is partly updated: some files are newer than others (a copy over an older checkout, or a pull that skipped a locally modified file) | `cd apps/datavault && git status`, settle any local change, then `git pull`; `bench --site <site> migrate`, `bench build`, `bench restart` |
| `A <field> that differs only in letter case, accents, or trailing spaces already exists` | the vault keeps one spelling per value on MariaDB; the export has a variant | expected — see §2.11; the row is a duplicate, not data loss |
| `No listed row matches this reason.` | the chosen chip's rows fell outside the 200 kept | read the chip count, or the CSV, not the table |

### 2.16 Roll back

```bash
# Stop the import first, if one is running.
bench --site <site> execute datavault.db_import.cancel_database_import --kwargs "{'job_id': '<job>'}"

# Return to the previous release.
cd apps/datavault && git checkout v2.1.2 && cd ../..
bench --site <site> migrate && bench build && bench --site <site> clear-cache
```

The import writes ordinary `Datavault Entry` and value records, so removing them is a
normal deletion of those documents (by their own permission rules); nothing about the
import is stored in a table of its own, and no patch or field is involved.

## Part 3 — The import folder: discovery without naming files

Everything above starts with a path you type. That works for one file; it stops working the
moment the organizer drops a file every night. Point Datavault at a folder instead and it finds
what is in it, reads each file to see whether it really is one of its own artifacts, imports what
you approve, and remembers what it did — so the same database is never offered twice, even after
it is renamed, copied, or deleted.

```
Databases in the import folder        /home/frappe/artifacts — 2 waiting · 3 imported · 1 deleted
[ Scan now ]  [ Import all waiting (2) ]

WAITING TO BE IMPORTED          2
  january.sqlite    [Ready]   12,500 rows · 3.1 MB          [ Import ] [ Use in the form ]
  february.sqlite   [Changed] 12,900 rows · 3.2 MB          [ Import again ] [ Use in the form ]

ALREADY IMPORTED                3
  december.sqlite   [Imported] 12,400 rows · 3.1 MB          [ Forget ]
DELETED FROM THE FOLDER         1
  november.sqlite   [Deleted] Imported on 2026-12-01 09:00; the file has since been deleted. [ Forget ]
NOT IMPORTABLE                  1
  notes.sqlite      [Not a database] This database was not written by the real-estate organizer.
```

### 3.1 Configure the folder

```bash
# Default when the key is absent: /home/frappe/artifacts
bench --site <site> set-config datavault_import_artifacts_path /srv/datavault/inbox

# 0 (default) — discovery is manual, from the page
# 1           — hourly: record new files and log what is waiting
# 2           — hourly: record new files and queue them for import
bench --site <site> set-config datavault_import_auto 1
bench --site <site> clear-cache
```

Level `2` needs a worker on the `long` queue, exactly like every other queued import:
`bench --site <site> worker --queue long`. With no worker the rows stay `Importing` and the
hourly sweep puts them back after six hours with *"The import did not report back"*.

The folder must be readable by the `frappe` user and must not be writable by anyone else:

```bash
mkdir -p /home/frappe/artifacts && chown frappe:frappe /home/frappe/artifacts && chmod 750 /home/frappe/artifacts
```

### 3.2 What it will and will not look at

| Rule | Why |
| --- | --- |
| Only paths inside the configured folder | a scan can never become an arbitrary file reader; `..` and absolute paths that escape are refused |
| Symlinks are skipped | a link pointing outside the folder would otherwise defeat the rule above |
| Depth 3, at most 2,000 files per scan | an accidental `/` still returns quickly; the page says when a scan was truncated |
| `.sqlite`, `.db`, `.sqlite3`, plus `.tmp`-style sidecars skipped | `-wal`, `-shm`, `-journal`, `.part`, `.crdownload`, `.lock` belong to a copy in flight, not to a database |
| Hidden files and dot-directories skipped | editors and sync clients leave debris |
| Opened `mode=ro` with `PRAGMA query_only` | the scanner can look at a file the app is importing, and the import can run while the organizer writes |
| Header and schema decide what a file is | a `.sqlite` extension is a hint, not a promise; a renamed database is still found |

Each candidate is described as one of: a Datavault artifact (`frappe_import` table and every
required column), another SQLite database, or not SQLite at all. A file that is being written
right now is reported as **locked** rather than as broken, because "wait" and "this is not a
database" are different instructions.

### 3.3 What "already imported" means

Three values identify a file, and they answer three different questions:

| Stored | Computed from | Answers |
| --- | --- | --- |
| `path_key` | sha256 of the absolute path | *is this the same file?* One row per path, indexed and unique |
| `fingerprint` | size + sha256 of the first and last 64 KB | *has it changed since we looked?* Cheap enough to recompute on every scan |
| `content_hash` | sha256 of the whole file | *is this the same database somewhere else?* Computed during the import |

The consequences are the point of the feature:

- **Imported once, never offered again.** The row stays `Imported`; the file stays in the folder;
  nothing imports it a second time.
- **A renamed or copied file is the same database.** A copy elsewhere in the folder is matched by
  `content_hash` and recorded as `duplicate_of` the original — it is not imported again.
- **A changed file comes back as `Changed`.** A re-run of the organizer that rewrote the artifact
  moves the fingerprint, so the artifact is offered again under its own label; the import is an
  upsert, so the rows it shares with the previous run are updated, not duplicated.
- **A deleted file is a fact, not an error.** The row becomes `Missing`, disappears from the
  waiting list, and says when it was imported. If the same bytes come back — a restore, a sync
  client doing its job — the row returns to `Imported` without re-importing.
- **A doubled click cannot double-import.** A row is claimed (`Importing`) before the job is
  queued; the second click is refused with *"This artifact is already being imported"*, and a
  claim older than six hours is released by the sweep.
- **Forget is explicit.** `Forget` deletes the record only — never the file — and the next scan
  offers the artifact again. That is the escape hatch after a bad import: forget, fix the file,
  import it again.

### 3.4 Use it without the page

```bash
# What is in the folder, and what state each file is in.
bench --site <site> execute datavault.api.import_queue.artifact_queue

# One artifact, with its description read from disk right now.
bench --site <site> execute datavault.api.import_queue.artifact_detail --kwargs "{'name': 'ARTIFACT-000001'}"

# Queue everything that is waiting (background=1) or import it now (background=0).
bench --site <site> execute datavault.api.import_queue.import_artifacts --kwargs "{'background': 1}"

# Just these two, as an insert-only load.
bench --site <site> execute datavault.api.import_queue.import_artifacts \
  --kwargs "{'names': '["ARTIFACT-000001", "ARTIFACT-000002"]', 'import_type': 'insert', 'background': 1}"

# Forget a record so the file is offered again.
bench --site <site> execute datavault.api.import_queue.forget_artifact --kwargs "{'name': 'ARTIFACT-000001'}"
```

All five require the same `import` right as the page. `names` accepts a JSON list, a Python list,
or a single name; an artifact that is not waiting is refused by name rather than silently
skipped.

### 3.5 Queued, importing, imported

A click on **Import all waiting** used to claim every file at once: on a folder of five hundred
artifacts every one of them said *Importing* for the ten hours the job took, and a worker that died
left five hundred files looking busy at the same time. Now the click **reserves** them:

| state | what it means | who can change it |
| --- | --- | --- |
| `Discovered` / `Changed` / `Failed` | ready to import | a click, or the hourly sweep |
| `Queued` | spoken for by a queued job, waiting its turn | the job that reserved it claims it as it starts |
| `Importing` | that file is being imported right now — one at a time | the worker, or the sweep if it goes silent |

A second click finds nothing left to reserve, so it cannot import the same file twice, and a job that
never starts is released by the sweep with *"The queued import never started; the artifact is ready
again"*. `Queued` is a new Select option on **Datavault Import Artifact**: run `bench migrate` once
after updating, or the state is rejected by the field's own validation.

### 3.6 Watch it

```bash
# The ledger, newest first: what was found, what was imported, what went away.
bench --site <site> mariadb --execute "SELECT name, file_name, state, rows_processed, imported_on \
  FROM \`tabDatavault Import Artifact\` ORDER BY modified DESC LIMIT 10;"

# The sweep's own line in the log, once an hour when datavault_import_auto is set.
tail -f logs/web.log | grep "Datavault import folder"
```

The ledger row keeps the job that did the work (`import_job`), the counts it reported, the reason
it was refused (`not_sqlite`, `not_datavault`, `locked`, `unreadable`, `empty`, `outside_root`),
and the last error, so a failure can be read without opening the log.

### 3.7 Big folders, slow disks, and the request timeout

A page load reconciles the folder with the ledger, and a web request cannot sit there forever: nginx
answers 504 long before a scan of a mounted share finishes. Three rules keep that from happening.

**The scan has a time budget.** `datavault_import_scan_seconds` (default 20, `0` for no limit):

```bash
bench --site <site> set-config datavault_import_scan_seconds 10
bench --site <site> clear-cache
```

When the budget runs out, the files it did not reach are still listed — name, size, and date, marked
as not read — and the page says so. Files are opened **newest first**, so the database that was just
dropped in is always read, and a deferred file keeps the state the ledger already has for it: a
deferred file is never called *unsupported*, and a file nothing has seen before simply waits for the
next scan. Press **Scan now** to continue where the budget stopped.

**Row counts are read only while they are cheap.** `COUNT(*)` is answered by counting the artifact's
b-tree entries, so it costs what the file's pages cost: 36 ms on this checkout's 176 MB, four-million
row artifact, minutes on a twenty-gigabyte one — and it cannot be interrupted halfway, because SQLite
answers it without stepping the virtual machine. So a file above `datavault_import_count_rows_max_mb`
(default **128**; `0` disables the bound) is not counted at all: its row count stays unknown until the
import reports what it actually processed. Nothing else changes about the file — it is still read,
still identified, still offered.

```bash
bench --site <site> set-config datavault_import_count_rows_max_mb 0   # count everything, however big
```

**A file nobody touched is not opened.** The ledger's rows go into the scan, so a file whose
fingerprint and size still match its stored row is answered from the ledger: the databases on the
folder stay closed. Two hundred 20 MB artifacts reconcile in 66 ms warm against 361 ms cold, and a
folder of two hundred multi-gigabyte ones costs a `stat` and two 64 KB reads per file.

**A poll does not scan.** While an import runs, the page asks for the list with `refresh: 0`, which
is answered from the ledger alone. Only the page load, **Scan now**, and the hourly sweep read the
disk.

Measured on this checkout (300 real artifacts of 20 rows each, local disk, ledger stubbed in memory
so the numbers are about the scan and the queries rather than the database round-trip):

| | 2.5.1 | 2.5.2 |
| --- | --- | --- |
| scan with row counts | 112 ms | — (only for files under the row-count bound) |
| scan without row counts | — | 87 ms |
| second scan of the same folder | 90 ms, **302 queries**, every file opened | **66 ms**, **4 queries**, **no file opened** |
| poll while an import runs | 60 ms (it scanned) | **1 ms** (no scan) |

The query count is the number that matters in production: each of those was a round-trip to the
site's database, once per file in the folder.

### 3.8 What this does not do

- It does not import from a network share that the `frappe` user cannot read; the scan reports the
  folder as missing rather than hanging.
- It does not watch the folder with inotify. Discovery runs when the page is opened, when **Scan
  now** is pressed, and hourly when `datavault_import_auto` is set.
- It does not touch the file: no rename, no delete, no move to a "done" folder. Tidying the inbox
  stays the operator's job (a cron job with `find -mtime` is the usual answer).
- It does not change the import contract: a discovered artifact is imported by the same runner,
  with the same dry run, lanes, pacing, pause, and failed-row reporting as a path typed by hand.

