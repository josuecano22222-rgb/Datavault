# Database compatibility audit

Covers MariaDB and PostgreSQL on Frappe 16.67.1, December 2026. "Before" is commit
`62de358`. How the app works now is in [docs/DATABASES.md](../docs/DATABASES.md).

## Scope

All Python, SQL, hooks, 9 DocTypes, 2 charts, 2 number cards, print format, pages, Vue
and JavaScript, and dependencies were searched for code that depends on the database.
The app has no script or query reports, scheduled tasks, child tables, Single DocTypes,
fixtures, notifications, JSON or numeric fields, sequences, or data patches, so there was
nothing to convert there. Value fields are `Data`, on both databases `varchar(140)`.

The plan was: tests that state the expected result independently of the database, run
them on the old code, fix what fails, gather engine-specific code in `database.py`, then
test the site's whole life on both.

## Incompatibilities and defects found

All are fixed. "Test" names a method in `datavault/tests/test_databases.py` unless
stated otherwise. The first eight failed on the old code. The ninth and tenth were
reproduced by script, and only the test of the ninth was run against the old behaviour.

| # | Where | Cause | Effect | Fix | Test |
| --- | --- | --- | --- | --- | --- |
| 1 | `api/security.py`, `validate_pagination` | Unlimited page number | SQL error 1064 on MariaDB, bigint error on PostgreSQL | Upper limit | `test_huge_page_number_is_an_empty_page` |
| 2 | `search/engine.py`, `_date_value` | End date plus one day after 9999-12-31 | Uncaught `OverflowError`, both | Last day is not increased | `test_date_filters_agree` |
| 3 | `datavault_config.py`, `is_storable` | NUL characters unchecked | Stored by MariaDB, `ValueError` on PostgreSQL | Refused by both | `test_text_that_one_database_cannot_store_is_refused_by_both` |
| 4 | Same | Half a surrogate pair unchecked | `UnicodeEncodeError`, both | Refused by both | Same |
| 5 | `CASE_INSENSITIVE_VALUES` | IPv6 relied on MariaDB's collation | One address stored twice on PostgreSQL | Compared without case | `test_addresses_differing_only_by_case_are_one_record` |
| 6 | `search/engine.py`, `_value_condition` | Password search used the plain column | Case mattered on PostgreSQL only | `fold_case` | `test_single_terms_in_every_mode` |
| 7 | `search/indexes.py` | Text index on the plain password | Would not serve the search of 6 | New index, old one dropped | `test_an_index_from_an_earlier_version_is_replaced` |
| 8 | `case_folding.py` and five other modules | Engine checks spread over the app | Easy to forget one | `database.py` | `test_database_rules.py` |
| 9 | `search/engine.py`, count and page query | MariaDB rewrites `EXISTS` to `IN` and reads the whole value table | 21 s for a common term with 1,000,000 entries, now 1.8 s | `search_statement` | `test_common_terms_do_not_read_a_whole_value_table_first` |
| 10 | `database.py`, `equal_ignoring_case` | `LIKE` finds no `straße` for `strasse`, but the unique index equates them | "Please try again", without end, on MariaDB | Compare with `=` | `test_addresses_that_only_the_collation_equates` |
| 11 | `search/engine.py`, `_date_value` | Time zone conversion beyond year 1 or 9999 | Uncaught `OverflowError`, both | Refused as invalid date | `test_date_filter_beyond_the_calendar_is_refused` |

Earlier commits of the same pull request fixed further PostgreSQL problems: lost
parallel saves, passwords in its error log, case in searches, slow saving, and JIT. They
are in the changelog.

One problem was outside the app: recent MariaDB clients refuse servers without TLS, which
stopped the CI job for MariaDB 10.11. The remedy is in the troubleshooting table.

## Verification

| What | MariaDB | PostgreSQL |
| --- | --- | --- |
| 87 bench tests | 11.8, 11.4, 10.11 | 18, 16, 14 |
| Install, upgrade from `4789c0f`, migrate twice, backup, restore into another site, uninstall, reinstall | Same versions | Same versions |
| Browser tests | 11.8 | 18 |
| Searches with 1,000,000 entries | 11.8 | 16 (before the last changes) |
| Moving entries to the other database with Excel | 18 entries, by hand | 18 entries, by hand |

After every step of the second row, a script compares each column of each Datavault
table: Unicode, Arabic, emoji, whitespace, NULL, and times to the microsecond.

## Status

- **Implemented and tested:** everything in the tables above.
- **Partially supported:** partial searches on MariaDB with very many values. They are
  correct, but take seconds, and about 7 seconds each with 8 at once.
- **Blocked by a requirement:** MariaDB refuses a password that differs from a stored one
  only in case, accents, or trailing spaces. Allowing it means changing the password
  column, which must stay as it is.
- **Outside this app:** Frappe v16 calls its PostgreSQL support experimental.
- **Not tested:** load through a production web server, more than 1,000,000 entries,
  database replication, and converting a whole site to the other database, for which no
  tool exists.
