"""Create the database indexes that Datavault searches rely on.

They are created on install and checked after every ``bench migrate``. Only indexes
are added: no column, DocType, or stored value changes. Each one is committed by
itself, so an interrupted run continues where it stopped.
"""

from __future__ import annotations

import frappe

from datavault.api.security import column_name, table_name
from datavault.case_folding import fold_case
from datavault.datavault_config import PRIMARY_DOCTYPE, VALUE_FIELDS
from datavault.search.engine import CASE_INSENSITIVE_FIELDS

# Every index also covers "name". Besides serving the sort order, this keeps Frappe's
# schema sync from dropping them: it removes single-column indexes that are not set in
# the DocType. The names must differ from field names for the same reason.
_ENTRY_INDEXES = {
	**{fieldname: f"{fieldname}_name" for fieldname in VALUE_FIELDS},
	"type": "type_name",
	"naming_series": "naming_series_name",
	"creation": "creation_name",
	"modified": "modified_name",
}
# Saving compares these with every stored value, ignoring case.
_COMPARED_IGNORING_CASE = ("domain_name", "email_address")
_NEWEST_FIRST = {"creation", "modified"}


def _index_name(suffix: str) -> str:
	return f"datavault_{suffix}_idx"


def _existing_indexes() -> set[str]:
	if frappe.db.db_type == "postgres":
		rows = frappe.db.sql(
			"""SELECT c.relname FROM pg_index i
			JOIN pg_class c ON c.oid = i.indexrelid
			JOIN pg_namespace n ON n.oid = c.relnamespace
			WHERE n.nspname = %s AND i.indisvalid""",
			(frappe.db.db_schema,),
		)
	else:
		rows = frappe.db.sql(
			"SELECT DISTINCT index_name FROM information_schema.statistics WHERE table_schema = DATABASE()"
		)
	return {row[0] for row in rows}


def _trigram_schema() -> str | None:
	"""Return the schema of PostgreSQL's pg_trgm extension, enabling it if allowed."""

	query = """SELECT n.nspname FROM pg_extension e
		JOIN pg_namespace n ON n.oid = e.extnamespace WHERE e.extname = 'pg_trgm'"""
	if not frappe.db.sql(query):
		try:
			frappe.db.sql_ddl("CREATE EXTENSION IF NOT EXISTS pg_trgm")
			# Part of creating indexes on install and migration, never of a request.
			frappe.db.commit()  # nosemgrep
		except Exception:
			frappe.db.rollback()
	rows = frappe.db.sql(query)
	return rows[0][0] if rows else None


def _index_definitions(is_postgres: bool, trigram_schema: str | None) -> dict[str, tuple[str, str]]:
	"""Return ``{index name: (table, definition)}``, built from Datavault's own fields."""

	definitions = {}
	entry_table = table_name(PRIMARY_DOCTYPE)
	for fieldname, suffix in _ENTRY_INDEXES.items():
		direction = " DESC" if fieldname in _NEWEST_FIRST else ""
		columns = f"({column_name(fieldname)}{direction}, {column_name('name')})"
		definitions[_index_name(f"entry_{suffix}")] = (entry_table, columns)
	if is_postgres:
		for fieldname in _COMPARED_IGNORING_CASE:
			doctype, value_field = VALUE_FIELDS[fieldname][:2]
			expression = fold_case(column_name(value_field), ascii_only=True)
			definitions[_index_name(f"{fieldname}_lower")] = (table_name(doctype), f"({expression})")
	if trigram_schema:
		searched = [
			(PRIMARY_DOCTYPE, "name", "entry_name", True),
			(PRIMARY_DOCTYPE, "naming_series", "entry_naming_series", True),
			*(
				(doctype, value_field, fieldname, fieldname in CASE_INSENSITIVE_FIELDS)
				for fieldname, (doctype, value_field, _alias, _label) in VALUE_FIELDS.items()
			),
		]
		operators = f"{column_name(trigram_schema)}.gin_trgm_ops"
		for doctype, fieldname, suffix, ignore_case in searched:
			# The expression must be the one that searches compare.
			column = column_name(fieldname)
			expression = fold_case(column, ascii_only=True) if ignore_case else column
			definitions[_index_name(f"{suffix}_text")] = (
				table_name(doctype),
				f"USING gin (({expression}) {operators})",
			)
	return definitions


def ensure_search_indexes() -> dict:
	"""Create missing search indexes and report them. Safe to run at any time."""

	is_postgres = frappe.db.db_type == "postgres"
	trigram_schema = _trigram_schema() if is_postgres else None
	if is_postgres and not trigram_schema:
		print(
			"Datavault: PostgreSQL's pg_trgm extension is not available, so partial searches stay slow. "
			"Ask the database administrator to run CREATE EXTENSION pg_trgm in this site's database, "
			"then run bench migrate again."
		)
	definitions = _index_definitions(is_postgres, trigram_schema)
	existing = _existing_indexes()
	missing = [name for name in definitions if name not in existing]
	for name in missing:
		table, definition = definitions[name]
		if is_postgres:
			# An interrupted build can leave an unusable index under this name.
			frappe.db.sql_ddl(f"DROP INDEX IF EXISTS {column_name(name)}")  # nosemgrep
		frappe.db.sql_ddl(f"CREATE INDEX {column_name(name)} ON {table} {definition}")  # nosemgrep
	if missing:
		# Without fresh statistics the planner may not choose the new indexes.
		for doctype in (PRIMARY_DOCTYPE, *(config[0] for config in VALUE_FIELDS.values())):
			statement = "ANALYZE" if is_postgres else "ANALYZE TABLE"
			frappe.db.sql_ddl(f"{statement} {table_name(doctype)}")  # nosemgrep
		# As above: MariaDB commits these statements by itself, PostgreSQL does not.
		frappe.db.commit()  # nosemgrep
	return {
		"created": missing,
		"already_present": sorted(set(definitions) - set(missing)),
		"partial_search_indexed": bool(trigram_schema),
	}
