"""Case-insensitive comparisons that database indexes can serve."""

from __future__ import annotations

import frappe

from datavault.api.security import column_name, table_name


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

	db_type = getattr(frappe.db, "db_type", None) or getattr(frappe.conf, "db_type", None) or "mariadb"
	if db_type == "mariadb":
		return expression
	return f'LOWER({expression} COLLATE "C")' if ascii_only else f"LOWER({expression})"


def equal_ignoring_case(doctype: str, fieldname: str, value: str) -> list:
	"""Return a Frappe filter for the records whose text equals ``value`` in any case.

	Frappe turns "like" into ILIKE on PostgreSQL, which no index serves: saving one Entry
	then reads every stored email address several times. There, find the names first.
	The caller's own query still applies the user's permissions to them.
	"""

	if getattr(frappe.db, "db_type", None) != "postgres":
		escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
		return [fieldname, "like", escaped]
	ascii_only = folds_as_ascii(value)
	column = fold_case(column_name(fieldname), ascii_only=ascii_only)
	# Identifiers come from Datavault's own field list and the value is bound.
	query = (
		f"SELECT {column_name('name')} FROM {table_name(doctype)} "  # nosemgrep
		f"WHERE {column} = {fold_case('%s', ascii_only=ascii_only)}"
	)
	names = [row[0] for row in frappe.db.sql(query, (value,))]
	return ["name", "in", names or [""]]
