# MariaDB and PostgreSQL

Datavault gives the same results on both databases, apart from the
[differences](#differences-that-remain) below. The same tests run on both.

## Which one to choose

| | MariaDB | PostgreSQL |
| --- | --- | --- |
| Status in Frappe v16 | The recommended database. Frappe's installation guide names 11.8 | `bench new-site` calls it "in development and considered experimental" |
| Other apps on the same site | Most Frappe apps need it | Check each app first |
| Tested with Datavault in CI | 11.8, 11.4, 10.11 | 18, 16, 14 |
| Partial search on large sites | Reads every value of the searched fields | Uses text indexes (`pg_trgm`) |
| Passwords that differ only in case, accents, or trailing spaces | The second one is refused | Stored separately |

Use MariaDB unless you have a reason not to. The main reason is partial searches in far
more than 100,000 entries, on a site that runs only Datavault; see
[Performance](#performance). Frappe's own limits on PostgreSQL then apply to the rest of
the site, and Datavault's tests do not cover those.

Other databases, such as SQLite, are refused during installation.

## Choosing is not converting

A site gets its database when it is created. **Changing `db_type` in `site_config.json`
does not move any data.** The site then looks for its tables in the other database, where
they do not exist. The same goes for restoring a MariaDB backup into a PostgreSQL site:
the files are not interchangeable.

### New site

```bash
# MariaDB
bench new-site <site> --db-type mariadb
# PostgreSQL
bench new-site <site> --db-type postgres --db-root-username postgres

bench --site <site> install-app datavault
```

On PostgreSQL, installation enables the `pg_trgm` extension if the site's database user
may do so. See [Large sites](../README.md#large-sites) if it prints a message about it.

### Moving Datavault's data to the other database

There is no tool that converts a whole Frappe site. Users, permissions, files, settings,
and other apps have to be set up again. Datavault's entries can be moved with Excel:

1. Back up the old site and keep it until the new one has been checked.
2. Create the new site as above. Do not change the old one.
3. On the old site, open **Datavault Entry → Menu → Export**, choose Excel and all
   records, and select Type and all value fields.
4. On the new site, import the file under **Data Import** with *Insert New Records*.
5. Compare the number of entries and check some of them on both sites. The import log
   lists every refused row.
6. Delete the file. It contains all passwords as plain text.

This was tested in both directions with 18 entries that contain Arabic, emoji,
combining characters, quotes, backslashes, and leading and trailing spaces: every value
arrived unchanged. Split large exports into several files.

It does **not** move entry IDs, owners, creation dates, comments, versions, values that no
entry uses, or deleted documents. From PostgreSQL to MariaDB, passwords that differ only
in case, accents, or trailing spaces are refused and appear in the import log.

## Differences that remain

They follow from the databases, and `TestDocumentedDifferences` checks the first two.

| Difference | MariaDB | PostgreSQL | Why it is not hidden |
| --- | --- | --- | --- |
| Passwords, usernames, URLs, and other values that differ only in case, accents, or trailing spaces | The second is refused with an explanation | Both are stored | Needs another collation on the value columns. The password field must not change |
| Accents in a search | `jose` also finds `José` | Finds only `jose`, in any case | Needs the `unaccent` extension and larger indexes |
| Order of names with accents or mixed case | Follows the collation | Follows the locale of the database | Same reason |
| Partial search | No text index | Text index with `pg_trgm` | MariaDB has no comparable index |

Case never separates email addresses, domains, or IP addresses on either database.
Letters that only a collation equates, such as `ß` and `ss`, follow the first row.

## Performance

Measured with 1,000,000 entries and 500,000 different values in each field, on the same
machine with 2 CPUs: MariaDB 11.8 with a buffer pool of 512 MB and PostgreSQL 16 with
`pg_trgm`. The test data differs, so compare the magnitudes rather than the digits.
Times are what the search page needs, in milliseconds.

| Search | MariaDB | PostgreSQL |
| --- | --- | --- |
| Empty list | 8 | 10 |
| Exact email address, one field | 6 | 27 |
| Part of a value, one field | 190 | not measured |
| Part of a value in all fields, few matches | 1,800 to 3,800 | 9 |
| Part of a value in all fields, very many matches | 1,800 | 80 |
| Create an entry | 13 | 30 |

With 8 simultaneous users, MariaDB answered 46 searches per second when most were exact
or in one field (median 20 ms, 95% within 0.8 s). When all of them were partial searches
over all fields, it answered 1.2 per second and each took about 7 seconds. On MariaDB
with this much data, search in one field (`email:name`) or with `exact` or `prefix`.

Searches stop after 30 seconds on both. No test has run through a production web server
or with more than 1,000,000 entries.

## How the app stays independent

```
API, DocTypes, import, export, reports
        │ frappe.get_list, frappe.get_doc, frappe.qb: Frappe writes the SQL
        │
        ├── search/engine.py ── builds searches from the functions below
        │
        ├── database.py ─────── everything that differs between the databases
        └── search/indexes.py ─ index definitions
```

`tests/test_database_rules.py` fails when an engine check, an engine-specific function or
statement, a driver import, or raw SQL appears in another module.

| Do | Do not |
| --- | --- |
| `frappe.get_list`, `frappe.get_all`, `frappe.qb`, `frappe.db.get_value` | Write SQL by hand where these suffice |
| Bind values: `frappe.db.sql(query, {"name": name})` | Put values into the SQL text |
| Name columns with `table_name()` and `column_name()` | Write backticks or double quotes in raw SQL |
| Compare text with `fold_case()` or `equal_ignoring_case()` | Rely on the collation, or write `ILIKE` |
| Add a function to `database.py` when the databases need different SQL, with a test in `test_databases.py` | Check `frappe.db.db_type` elsewhere |
| Undo a failed statement with a savepoint | Continue after a database error. PostgreSQL refuses every later statement |
| Pass every exception to `is_conflict()` before reporting it | Expect only deadlocks. PostgreSQL also reports `could not serialize access` |
| Validate text with `is_storable()` | Assume that every string can be stored |
| Sort by a unique column last, such as `name` | Page through rows with equal sort values |

Schema changes belong in the DocType JSON, and Frappe creates the columns on both. Patches
have to work on both, tolerate being run twice, and use `frappe.qb` or the functions
above. No data patch has been needed so far. Indexes are created by the `after_migrate`
hook, which only adds missing ones, so an interrupted run continues where it stopped.

## Backup, restore, upgrade, and removal

The commands are the same on both. Each step runs in CI with
[`lifecycle.sh`](../.github/scripts/lifecycle.sh), which compares every column of every
Datavault table after each one.

```bash
bench --site <site> backup --with-files
bench --site <site> restore <file>.sql.gz --db-root-password <password>
bench --site <site> migrate
bench --site <site> uninstall-app datavault
```

- Restore into a site of the same database type, then run `migrate`.
- PostgreSQL's client has to be at least as new as its server, or `pg_dump` refuses.
- For PostgreSQL, add `--db-root-username postgres` when restoring.
- Copy `encryption_key` from the old `site_config.json` when moving to another server.
- Uninstalling deletes all entries and values. Copies in **Deleted Document** and in
  backups remain. Remove the former first with the command under
  [Cleaning up stored text](../README.md#cleaning-up-stored-text).

## Troubleshooting

| Symptom | Cause and remedy |
| --- | --- |
| Migration mentions `pg_trgm` | Its message contains the command for the database administrator |
| `current transaction is aborted` (PostgreSQL) | An earlier statement failed. The first error in the log is the cause |
| HTTP 409 "Another user saved related data" | Two requests changed the same records. Repeat the request |
| "A matching … record already exists" for a value you cannot find | It differs only in case, accents, or trailing spaces (MariaDB) |
| "… contains a character that cannot be stored" | The text contains NUL or half of a character pair, usually from a broken file |
| `server version mismatch` during backup | Install the PostgreSQL client of the server's version |
| `SSL is required, but the server does not support it` while creating or restoring a site | A recent MariaDB client with a server before 11.4. Enable TLS on the server. If it runs on the same machine, `skip-ssl` under `[client]` in the client's configuration also works |
| Restore fails with `file: command not found` | Install the `file` package. Frappe needs it |

## Tests

```bash
bench --site <test-site> run-tests --app datavault                     # on either database
bench --site <test-site> run-tests --module datavault.tests.test_databases
.github/scripts/lifecycle.sh <previous commit> <options for bench new-site>  # in the bench
```

Findings and evidence are in [the audit](../bench-evidence/DATABASES.md).

`test_databases.py` never takes an expected result from the database. For searches it
compares the SQL with a simple implementation in Python, for about 180 generated queries.

CI runs all of this on every version in the table above. The job **Database
compatibility** fails unless every one of them succeeded. To block merging, make it a
required status check for `main` under **Settings → Branches** in GitHub.

