"""Inspect Datavault indexes without changing the database.

Automatic DDL is deliberately disabled.  Index choices must be based on the
installed database's existing indexes and measured query plans; a migration cannot
make that determination safely.
"""

from __future__ import annotations

import re

import frappe

from datavault.api.security import table_name
from datavault.datavault_config import PRIMARY_DOCTYPE, VALUE_FIELDS

# Candidates are for inspection only.  Specialized value fields already have
# unique constraints and are not candidates for duplicate single-column indexes.
INDEX_CANDIDATES = [
	("type",),
	("creation",),
	("modified",),
	("naming_series",),
	*((fieldname,) for fieldname in VALUE_FIELDS),
]


def _mariadb_indexes(doctype: str) -> set[tuple[str, ...]]:
	# table_name() quotes a DocType name from Datavault's own configuration.
	rows = frappe.db.sql(f"SHOW INDEX FROM {table_name(doctype)}", as_dict=True)  # nosemgrep
	grouped: dict[str, list[tuple[int, str]]] = {}
	for row in rows:
		grouped.setdefault(row.get("Key_name"), []).append(
			(int(row.get("Seq_in_index")), row.get("Column_name"))
		)
	return {tuple(column for _, column in sorted(columns)) for columns in grouped.values()}


def _postgres_indexes(doctype: str) -> set[tuple[str, ...]]:
	schema = getattr(frappe.db, "db_schema", None) or "public"
	rows = frappe.db.sql(
		"SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = %s AND tablename = %s",
		(schema, f"tab{doctype}"),
		as_dict=True,
	)
	indexes = set()
	for row in rows:
		match = re.search(r"\(([^)]*)\)", row.get("indexdef") or "")
		if not match:
			continue
		parts = match.group(1).split(",")
		columns = [part.strip().strip('"`). ') for part in parts]
		if all(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", column) for column in columns):
			indexes.add(tuple(columns))
	return indexes


def _existing_indexes(doctype: str) -> set[tuple[str, ...]]:
	db_type = getattr(frappe.db, "db_type", None) or getattr(frappe.conf, "db_type", None)
	if db_type == "postgres":
		return _postgres_indexes(doctype)
	return _mariadb_indexes(doctype)


def execute():
	"""Return a read-only index report for a subsequent benchmark-reviewed migration."""

	existing = _existing_indexes(PRIMARY_DOCTYPE)
	missing = [fields for fields in INDEX_CANDIDATES if fields not in existing]
	report = {
		"doctype": PRIMARY_DOCTYPE,
		"database": getattr(frappe.db, "db_type", None) or getattr(frappe.conf, "db_type", None),
		"existing_indexes": sorted(existing),
		"missing_candidates": missing,
		"ddl_applied": False,
	}
	frappe.logger("datavault").info(
		"Datavault index inspection complete",
		extra={"candidate_count": len(missing), "ddl_applied": False},
	)
	return report
