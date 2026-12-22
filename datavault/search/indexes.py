"""Create the database indexes that Datavault searches rely on.

They are created on install and checked after every ``bench migrate``. Only indexes
are added: no column, DocType, or stored value changes. Each one is committed by
itself, so an interrupted run continues where it stopped.
"""

from __future__ import annotations

import frappe

from datavault.database import column_name, fold_case, is_postgres, refresh_statistics, table_name
from datavault.datavault_config import CASE_INSENSITIVE_VALUES, PRIMARY_DOCTYPE, VALUE_FIELDS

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
_NEWEST_FIRST = {"creation", "modified"}
# Pre-release versions compared passwords with their case. An index keeps its expression,
# so the current one needs another name.
_REPLACED_INDEXES = ("datavault_password_text_idx",)


def _index_name(suffix: str) -> str:
	return f"datavault_{suffix}_idx"


def _existing_indexes() -> set[str]:
	if is_postgres():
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


def _index_definitions(trigram_schema: str | None) -> dict[str, tuple[str, str]]:
	"""Return ``{index name: (table, definition)}``, built from Datavault's own fields."""

	definitions = {}
	entry_table = table_name(PRIMARY_DOCTYPE)
	for fieldname, suffix in _ENTRY_INDEXES.items():
		direction = " DESC" if fieldname in _NEWEST_FIRST else ""
		columns = f"({column_name(fieldname)}{direction}, {column_name('name')})"
		definitions[_index_name(f"entry_{suffix}")] = (entry_table, columns)
	if is_postgres():
		# Saving compares these with every stored value, ignoring case.
		for fieldname in sorted(CASE_INSENSITIVE_VALUES):
			doctype, value_field = VALUE_FIELDS[fieldname][:2]
			expression = fold_case(column_name(value_field), ascii_only=True)
			definitions[_index_name(f"{fieldname}_lower")] = (table_name(doctype), f"({expression})")
	if trigram_schema:
		searched = [
			(PRIMARY_DOCTYPE, "name", "entry_name"),
			(PRIMARY_DOCTYPE, "naming_series", "entry_naming_series"),
			*(
				(config[0], config[1], "password_lower" if fieldname == "password" else fieldname)
				for fieldname, config in VALUE_FIELDS.items()
			),
		]
		operators = f"{column_name(trigram_schema)}.gin_trgm_ops"
		for doctype, fieldname, suffix in searched:
			# The expression must be the one that searches compare.
			expression = fold_case(column_name(fieldname), ascii_only=True)
			definitions[_index_name(f"{suffix}_text")] = (
				table_name(doctype),
				f"USING gin (({expression}) {operators})",
			)
	return definitions


def ensure_search_indexes() -> dict:
	"""Create missing search indexes and report them. Safe to run at any time."""

	postgres = is_postgres()
	trigram_schema = _trigram_schema() if postgres else None
	if postgres and not trigram_schema:
		print(
			"Datavault: PostgreSQL's pg_trgm extension is not available, so partial searches stay slow. "
			"Ask the database administrator to run CREATE EXTENSION pg_trgm in this site's database, "
			"then run bench migrate again."
		)
	definitions = _index_definitions(trigram_schema)
	existing = _existing_indexes()
	missing = [name for name in definitions if name not in existing]
	for name in _REPLACED_INDEXES:
		if postgres and name in existing:
			frappe.db.sql_ddl(f"DROP INDEX {column_name(name)}")  # nosemgrep
	for name in missing:
		table, definition = definitions[name]
		if postgres:
			# An interrupted build can leave an unusable index under this name.
			frappe.db.sql_ddl(f"DROP INDEX IF EXISTS {column_name(name)}")  # nosemgrep
		frappe.db.sql_ddl(f"CREATE INDEX {column_name(name)} ON {table} {definition}")  # nosemgrep
	if missing:
		# Without fresh statistics the planner may not choose the new indexes.
		refresh_statistics((PRIMARY_DOCTYPE, *(config[0] for config in VALUE_FIELDS.values())))
	# As above: MariaDB commits these statements by itself, PostgreSQL does not.
	frappe.db.commit()  # nosemgrep
	return {
		"created": missing,
		"already_present": sorted(set(definitions) - set(missing)),
		"partial_search_indexed": bool(trigram_schema),
	}
