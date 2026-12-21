### Datavault

Secure Data Management Platform

### Installation

You can install this app using the [bench](https://github.com/frappe/bench) CLI:

```bash
cd $PATH_TO_YOUR_BENCH
bench get-app $URL_OF_THIS_REPO --branch main
bench install-app datavault
```

### Frappe Desk navigation

The app ships a Datavault Apps-screen icon, a standard **Datavault Home**
Workspace, a module Sidebar, and an app Dock for current Frappe v16 Desk
navigation. Open **Apps → Datavault** to reach the Workspace and the **Datavault
Console**. The legacy Desktop Icon grid is not required for new installations.

The console and search page use Vue single-file components bundled by Frappe;
run `bench build` after changing frontend source. Native Workspace number cards,
charts, recent-entry quick lists, tool cards, and specification blocks use the
same DocType permissions as the rest of Desk.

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

For **Update Existing Records** or **Insert or Update Records**, include an
**Entry ID** column. New-record imports do not require it.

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

### Translation

Datavault uses Frappe's gettext workflow rather than a separate translation
runtime. Python validation and API messages use `_()`, Desk JavaScript and Vue
strings use `__()`, and DocType, workspace, sidebar, and print-template text is
provided through Frappe's standard extractors. Translation values and secret
Datavault data are kept separate; saved values are never treated as UI messages.

The complete Arabic catalog is maintained at `datavault/locale/ar.po`. To
compile it on a Frappe bench:

```bash
bench generate-pot-file --app datavault
bench update-po-files --app datavault --locale ar
bench compile-po-to-mo --app datavault --locale ar
bench build --app datavault
```

Set the site user's language to Arabic (`ar`) to preview it. The same workflow
applies to other locales; create a new catalog with `bench create-po-file <locale>
--app datavault`. After adding or changing translatable source text, regenerate
the POT and sync PO files before compiling.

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
- Methods that create or change data (`create_entry`, `update_entry`,
  `resolve_link`, `find_or_create_value`, `bulk_create_entries`, and
  `retry_failed_entries`) accept **POST** only.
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
  restored. Purge it from that list, or set a retention period in **Log Settings**.
- **Error Log** can include the request data of an API call that crashes. Restrict
  access to it and set a retention period.

Bulk jobs are encrypted while queued, so their values do not reach Redis, worker
logs, or the Error Log. To limit exposure, restrict the **Password Datavault**
role permissions, use HTTPS, and encrypt database backups and disks.

### Repairing entries duplicated by older versions

Before this fix, duplicating an Entry in the form stored the password record's
internal ID as the copy's password. This read-only MariaDB query lists the
affected entries and the record that holds the intended password:

```sql
SELECT e.name AS entry, original.name AS original_password_record
FROM `tabDatavault Entry` e
JOIN `tabPassword Datavault` stored ON stored.name = e.password
JOIN `tabPassword Datavault` original ON original.name = stored.password;
```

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
pip install pytest openpyxl xlrd jinja2
python -m pytest datavault/tests
node --test datavault/tests/js/*.test.mjs
```

The integration tests need a Frappe v16 site:

```bash
bench --site <test-site> set-config allow_tests true
bench --site <test-site> run-tests --app datavault
```

### CI

This app can use GitHub Actions for CI. The following workflows are configured:

- CI: Runs on every pull request and every push to `main`. One job runs the
  stub-based Python tests and the JavaScript tests without Frappe; the other
  installs the app on Frappe `version-16` with MariaDB and runs the rest.
- Linters: Runs [Frappe Semgrep Rules](https://github.com/frappe/semgrep-rules) and [pip-audit](https://pypi.org/project/pip-audit/) on every pull request.


### License

mit
