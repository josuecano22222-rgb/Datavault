"""The only place, with ``search/indexes.py``, that knows which database a site uses.

Everything else goes through Frappe's own APIs or the functions below, so business logic
is written once. ``tests/test_database_rules.py`` fails when an engine check or an
engine-specific SQL feature appears anywhere else. See ``docs/DATABASES.md``.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from typing import Any

import frappe

from datavault.translation import _

SUPPORTED_ENGINES = ("mariadb", "postgres")


def engine() -> str:
	return frappe.db.db_type


def is_postgres() -> bool:
	return engine() == "postgres"


def require_supported_engine() -> None:
	"""Refuse installation on an engine this app is not tested with, such as SQLite."""

	if engine() not in SUPPORTED_ENGINES:
		frappe.throw(_("Datavault supports only MariaDB and PostgreSQL"))


# Identifiers


def quote_identifier(identifier: str) -> str:
	"""Quote a whitelisted SQL identifier for the active database."""

	if not identifier or any(char in identifier for char in '\x00`"'):
		raise ValueError("Invalid SQL identifier")
	quote = '"' if is_postgres() else "`"
	return f"{quote}{identifier}{quote}"


def table_name(doctype: str) -> str:
	return quote_identifier(f"tab{doctype}")


def column_name(fieldname: str) -> str:
	return quote_identifier(fieldname)


def qualified_column(doctype: str, fieldname: str) -> str:
	return f"{table_name(doctype)}.{column_name(fieldname)}"


# Text comparison


def folds_as_ascii(value: str) -> bool:
	"""Whether only the letters A to Z in this text have another case.

	This includes scripts without case, such as Arabic, so they can use the same index.
	"""

	return all(char.isascii() or char.lower() == char.upper() for char in value)


def fold_case(expression: str, *, ascii_only: bool = False) -> str:
	"""Make a comparison operand case-insensitive without defeating indexes.

	Frappe creates MariaDB tables with a case-insensitive collation, so wrapping the
	column in LOWER() changes nothing except preventing use of its index.

	PostgreSQL's LOWER() follows the database locale, which is many times slower than
	folding A to Z. ``ascii_only`` says the search text needs nothing more than that.
	Datavault's PostgreSQL indexes are on that same expression.
	"""

	if not is_postgres():
		return expression
	return f'LOWER({expression} COLLATE "C")' if ascii_only else f"LOWER({expression})"


def equal_ignoring_case(doctype: str, fieldname: str, value: str) -> list:
	"""Return a Frappe filter for the records whose text equals ``value`` in any case.

	Frappe turns "like" into ILIKE on PostgreSQL, which no index serves: saving one Entry
	then reads every stored email address several times. There, find the names first.
	The caller's own query still applies the user's permissions to them.
	"""

	if not is_postgres():
		# Compares as the unique index does. LIKE does not: it finds no "straße" for
		# "strasse", which the index then refuses as a duplicate.
		return [fieldname, "=", value]
	ascii_only = folds_as_ascii(value)
	column = fold_case(column_name(fieldname), ascii_only=ascii_only)
	# Identifiers come from Datavault's own field list and the value is bound.
	query = (
		f"SELECT {column_name('name')} FROM {table_name(doctype)} "  # nosemgrep
		f"WHERE {column} = {fold_case('%s', ascii_only=ascii_only)}"
	)
	names = [row[0] for row in frappe.db.sql(query, (value,))]
	return ["name", "in", names or [""]]


# Writes


def value_is_free(doctype: str, fieldname: str, value: str) -> bool:
	"""Check a unique value against simultaneous writers, just before the real write.

	PostgreSQL's unique-key error contains the duplicate text, and Frappe prints every
	PostgreSQL error to the server log. ``ON CONFLICT`` waits for the other transaction
	like the real write would, but its outcome does not name the value. MariaDB needs no
	such step: Frappe does not print its errors.
	"""

	if not is_postgres():
		return True
	reserved = f"reserve-{frappe.generate_hash(length=32)}"
	columns = f"{column_name('name')}, {column_name(fieldname)}"
	# The DocType and field names come from the controller class, not from the request.
	insert = f"INSERT INTO {table_name(doctype)} ({columns})"  # nosemgrep
	query = insert + ' VALUES (%s, %s) ON CONFLICT DO NOTHING RETURNING "name"'
	if not frappe.db.sql(query, (reserved, value)):
		return False
	frappe.db.delete(doctype, {"name": reserved})
	return True


# Large reads


def distinct_source(doctype: str, fieldname: str) -> str:
	"""Return a FROM item for a condition on a column with few distinct values.

	MariaDB reads the distinct values from the column's index. PostgreSQL has no such
	index scan, and stops at the first match in the table itself instead.
	"""

	table = table_name(doctype)
	if is_postgres():
		return table
	return f"(SELECT DISTINCT {column_name(fieldname)} FROM {table}) AS {table}"


def prepare_search() -> None:
	"""Tune the current transaction for a search; this ends with the transaction."""

	if is_postgres():
		# On large tables PostgreSQL compiles these queries first, which takes far
		# longer than running them.
		frappe.db.sql("SET LOCAL jit = off")


def search_statement(select: str) -> str:
	"""Return the SELECT of a search in the form that the database runs well.

	MariaDB turns the EXISTS conditions of a search into IN, and then reads a whole value
	table before it returns the first entry. With 500,000 values and a common term that
	takes eight seconds, while looking up the values of each entry takes milliseconds.
	The setting applies to this statement only.
	"""

	if is_postgres():
		return select
	return f"SET STATEMENT optimizer_switch='exists_to_in=off' FOR {select}"


@contextmanager
def short_lock_wait(seconds: int) -> Iterator[None]:
	"""Limit how long this session waits for a row held by a concurrent writer.

	MariaDB's default InnoDB lock wait of 50 s can outlast a Desk request, turning an optional
	refresh of the import ledger into a 500. A short wait lets that write fail fast and leave the
	row for the next scan. The previous value is restored on exit so pooled connections keep the
	site's setting; PostgreSQL and restricted database users are left alone.
	"""

	previous = None
	try:
		if not is_postgres():
			rows = frappe.db.sql("SELECT @@session.innodb_lock_wait_timeout")  # nosemgrep
			previous = rows[0][0]
			# A hardcoded integer, never user input.
			frappe.db.sql(f"SET SESSION innodb_lock_wait_timeout = {int(seconds)}")  # nosemgrep
	except Exception:
		previous = None
	try:
		yield
	finally:
		if previous is not None:
			try:
				frappe.db.sql(f"SET SESSION innodb_lock_wait_timeout = {int(previous)}")  # nosemgrep
			except Exception:
				pass


@contextmanager
def memory_for_counting() -> Iterator[None]:
	"""Give PostgreSQL enough memory to hash the values while counting.

	With the default 4 MB it looks up millions of values one by one, which is four times
	slower. A higher setting is never lowered.
	"""

	if not is_postgres():
		yield
		return
	frappe.db.sql(
		"""SELECT set_config('work_mem', '64MB', true) FROM pg_settings
		WHERE name = 'work_mem' AND setting::bigint < 65536"""
	)
	yield
	frappe.db.sql("SET LOCAL work_mem TO DEFAULT")


def _flatten_plan(node: dict, depth: int = 0) -> list[dict]:
	row = {key: value for key, value in node.items() if not isinstance(value, (list, dict))}
	rows = [{"depth": depth, **row}]
	for child in node.get("Plans", ()):
		rows.extend(_flatten_plan(child, depth + 1))
	return rows


def query_plan(select: str, params: dict[str, Any]) -> list[dict]:
	"""Return the plan of a SELECT without running it, one dictionary per step."""

	if not is_postgres():
		# Callers build the statement from Datavault's own field list and bind values.
		return frappe.db.sql(search_statement(f"EXPLAIN {select}"), params, as_dict=True)  # nosemgrep
	# PostgreSQL's text plan mixes structure with search values in one string.
	# The JSON form keeps them apart, so the caller can drop only the values.
	rows = frappe.db.sql(f"EXPLAIN (FORMAT JSON) {select}", params, as_list=True)  # nosemgrep
	plan = rows[0][0]
	if isinstance(plan, str):
		plan = json.loads(plan)
	return _flatten_plan(plan[0]["Plan"])


def connection_capacity() -> dict[str, Any]:
	"""Return the connection limit, how many are in use, and what is left to spare.

	Read through the server's own counters, so an import can size itself against the
	connections this site actually has instead of guessing. A restricted database user
	may not be allowed to read them; the caller gets ``None`` and does not constrain.
	"""

	engine_name = engine()
	if is_postgres():
		limit_rows = frappe.db.sql("SHOW max_connections")  # nosemgrep
		used_rows = frappe.db.sql("SELECT COUNT(*) FROM pg_stat_activity")  # nosemgrep
		limit = int(limit_rows[0][0]) if limit_rows else None
		used = int(used_rows[0][0]) if used_rows else None
	else:
		limit_rows = frappe.db.sql("SHOW VARIABLES LIKE 'max_connections'")  # nosemgrep
		used_rows = frappe.db.sql("SHOW STATUS LIKE 'Threads_connected'")  # nosemgrep
		limit = int(limit_rows[0][1]) if limit_rows else None
		used = int(used_rows[0][1]) if used_rows else None
	free = None if limit is None or used is None else max(0, limit - used)
	return {"engine": engine_name, "limit": limit, "in_use": used, "free": free}


def refresh_statistics(doctypes: Iterable[str]) -> None:
	"""Update the planner's statistics. MariaDB commits the transaction; PostgreSQL does not."""

	for doctype in doctypes:
		if is_postgres():
			frappe.db.sql(f"ANALYZE {table_name(doctype)}")  # nosemgrep
		else:
			frappe.db.sql_ddl(f"ANALYZE TABLE {table_name(doctype)}")  # nosemgrep
