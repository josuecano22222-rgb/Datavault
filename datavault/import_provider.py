"""Frappe Data Import provider for Datavault Entry spreadsheets.

Frappe 16's Data Import provider hook lets this app use the standard file
upload, preview, row skipping, background progress, and import log while keeping
Datavault's raw-value/type resolution in one place.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import frappe

from datavault.api.entries import create_import_entry, find_import_entry, update_import_entry
from datavault.datavault_config import PRIMARY_DOCTYPE, VALUE_FIELDS
from datavault.import_utils import ImportRowAnalysis, analyze_import_row, complete_import_row
from datavault.translation import _

try:
	from frappe.core.doctype.data_import.import_provider import ImportProvider
except ImportError:  # pragma: no cover - permits source checks on older Frappe versions

	class ImportProvider:  # type: ignore[no-redef]
		pass


# These labels intentionally match the columns in the supplied spreadsheet.
# Frappe 16 uses parent-field labels for automatic column matching.
_IMPORT_LABELS = {
	"url_name": "Url Name",
	"domain_name": "Domain Name",
	"email_address": "Email Address",
	"username": "Username",
	"phone": "Phone",
	"password": "Password",
	"ipv4_or_ipv6": "Ipv4 OR Ipv6",
	"unknown": "Unknown",
}
# Frappe matches a column header against labels and fieldnames exactly. The
# supplied workbook's padded IP header therefore needs a provider-schema
# alias whose fieldname the row analyzer can canonicalize back to the IP field.
_IMPORT_HEADER_ALIASES = {" Ipv4 OR Ipv6": "ipv4_or_ipv6"}
_IMPORT_FIELDNAMES = {*VALUE_FIELDS, "type", "naming_series", "entry_name", "name", *_IMPORT_HEADER_ALIASES}


_UPDATE = "Update Existing Records"
_UPSERT = "Insert or Update Records"


def _field(fieldname: str, label: str) -> dict[str, Any]:
	return {
		"fieldname": fieldname,
		"label": label,
		"fieldtype": "Data",
		"parent": PRIMARY_DOCTYPE,
	}


def _provider_schema() -> dict[str, Any]:
	fields = [_field(fieldname, _IMPORT_LABELS[fieldname]) for fieldname in VALUE_FIELDS]
	fields.extend(
		_field(header, f"{_IMPORT_LABELS[fieldname]} (padded header alias)")
		for header, fieldname in _IMPORT_HEADER_ALIASES.items()
	)
	fields.extend(
		[
			_field("type", "Type"),
			_field("naming_series", "Naming Series"),
			# This is import-only metadata, not a new DocType field. It is optional:
			# without it, an update finds its Entry by the other values of the row.
			_field("entry_name", "Entry ID"),
		]
	)
	return {"fields": fields, "child_tables": []}


def _get(value: Any, key: str, default: Any = None) -> Any:
	if isinstance(value, Mapping):
		return value.get(key, default)
	return getattr(value, key, default)


def _row_values(import_file: Any, row: Any) -> dict[str, Any]:
	"""Read raw cells by their provider-mapped fieldname, preserving cell text."""

	values: dict[str, Any] = {}
	data = _get(row, "data", []) or []
	for column in _get(_get(import_file, "header"), "columns", []) or []:
		df = _get(column, "df")
		if not df or _get(column, "skip_import"):
			continue
		fieldname = _get(df, "fieldname")
		if fieldname not in _IMPORT_FIELDNAMES:
			continue
		index = _get(column, "index")
		if index is not None and 0 <= index < len(data):
			value = data[index]
			if value not in (None, ""):
				values[fieldname] = value
	return values


def _invalid_row(analysis: ImportRowAnalysis) -> None:
	if analysis.errors or not analysis.combination_type:
		message = "; ".join(analysis.errors) or "Select a valid Datavault combination type"
		frappe.throw(_("Datavault row is invalid: {0}").format(message), frappe.ValidationError)


def _entry_data(analysis: ImportRowAnalysis) -> dict[str, str]:
	data = {"type": analysis.combination_type}
	if analysis.naming_series:
		data["naming_series"] = analysis.naming_series
	return data


def _entry_values(analysis: ImportRowAnalysis) -> dict[str, str]:
	# Empty optional cells are omitted rather than creating empty specialized
	# records. Required empty cells have already been reported by the analyzer.
	return {fieldname: value for fieldname, value in analysis.values.items() if value}


class _LazyDocument:
	"""The document a row produced, read only if something actually looks at it.

	Frappe's own importer loop ignores the document for a plain DocType, and `datavault.db_import`
	ignores it on purpose: the row has already been written, and re-reading it with every link
	resolved cost a query per row and answered nobody. Attribute access still works, so a caller that
	does want the document gets the real one — once.
	"""

	__slots__ = ("_document", "_name")

	def __init__(self, name: str):
		self._name = name
		self._document = None

	def _load(self):
		if self._document is None:
			self._document = _document(self._name)
		return self._document

	@property
	def name(self) -> str:
		return self._name

	def get(self, key, default=None):
		if key == "name":
			return self._name
		document = self._load()
		reader = getattr(document, "get", None)
		return reader(key, default) if callable(reader) else getattr(document, key, default)

	def __getattr__(self, attribute):
		return getattr(self._load(), attribute)

	def __repr__(self) -> str:
		return f"<datavault entry {self._name}>"


def _document(name: str):
	return frappe.get_doc(PRIMARY_DOCTYPE, name)


def _import_action(update: bool) -> str | None:
	# Import lazily so the module remains importable by source-check tooling on
	# Frappe versions that predate the provider API.
	from frappe.core.doctype.data_import.importer import ACTION_INSERT, ACTION_UPDATE

	return ACTION_UPDATE if update else ACTION_INSERT


class DatavaultEntryImportProvider(ImportProvider):
	"""Create or update Datavault Entry documents from raw spreadsheet cells."""

	def get_import_fields(self) -> dict[str, Any] | None:
		return _provider_schema()

	def validate(self, import_file) -> list[dict[str, Any]]:
		"""Analyze every row for the preview without exposing cell values."""

		warnings: list[dict[str, Any]] = []
		rows = _get(import_file, "data", []) or []
		columns = _get(_get(import_file, "header"), "columns", []) or []
		for column in columns:
			df = _get(column, "df")
			fieldname = _get(df, "fieldname")
			map_to_field = _get(column, "map_to_field")
			# Frappe normally ignores an unmapped column after an informational
			# warning. Datavault must not silently discard a populated value.
			# The user can map it in Preview or explicitly choose Don't Import.
			header_title = _get(column, "header_title")
			unmapped = not df and map_to_field != "Don't Import"
			unsupported = bool(df and fieldname not in _IMPORT_FIELDNAMES)
			if not unmapped and not unsupported:
				continue
			index = _get(column, "index")
			for row in rows:
				data = _get(row, "data", []) or []
				if index is None or not 0 <= index < len(data) or data[index] in (None, ""):
					continue
				column_label = header_title or _("Untitled column")
				message = (
					_("Column {0} is not mapped; map it or choose Don't Import").format(column_label)
					if unmapped
					else _("Column {0} is not supported for Datavault import").format(column_label)
				)
				warnings.append(
					{
						"row": _get(row, "row_number"),
						"message": _("Datavault: {0}").format(message),
						"type": "datavault_unmapped_column",
					}
				)

		# Which Entry a row updates is only known during the import, so an incomplete
		# row is not reported here when it may be an update.
		partial = _get(import_file, "import_type") in (_UPDATE, _UPSERT)
		for row in rows:
			analysis = analyze_import_row(_row_values(import_file, row), partial=partial)
			if not partial and analysis.entry_name:
				analysis.notes.append(_("New entries receive a new ID; the ID in this row is not used"))
			for message in [*analysis.errors, *analysis.notes]:
				warnings.append(
					{
						"row": _get(row, "row_number"),
						"message": _("Datavault: {0}").format(message),
						# Invalid rows fail independently in import_row. A single
						# incomplete row must not block all other valid rows.
						"type": "info",
					}
				)
		return warnings

	def _find_target(self, row: Mapping[str, Any], *, allow_missing: bool) -> dict | None:
		"""Return the Entry a row updates, or None if the row is a new Entry.

		An ID decides by itself. Otherwise the row's other values must single out one
		Entry; several matches are an error, because guessing would overwrite a password.
		"""

		analysis = analyze_import_row(row, partial=True)
		if analysis.errors:
			frappe.throw(
				_("Datavault row is invalid: {0}").format("; ".join(analysis.errors)), frappe.ValidationError
			)
		# A row that is a valid Entry by itself is only the same Entry as one with exactly
		# these fields. Otherwise importing "email" would overwrite "email and URL".
		complete = allow_missing and not analyze_import_row(row).errors
		target = find_import_entry(analysis.entry_name, _entry_values(analysis), same_fields_only=complete)
		if target or allow_missing:
			return target
		if analysis.entry_name:
			frappe.throw(_("Entry {0} does not exist").format(analysis.entry_name), frappe.ValidationError)
		frappe.throw(
			_(
				"No existing entry has all the values in this row. To add or change an identifying value, add the entry's ID"
			),
			frappe.ValidationError,
		)

	def prefetch_rows(self, rows) -> int:
		"""Resolve a whole batch's values with one query per field, before it is written.

		The import asks the database the same question once per value of every row: does a record
		for this value exist? A batch of five hundred rows repeats a few hundred values, so one
		``IN (…)`` per field answers all of them. The rows and their outcomes are untouched — the
		per-row lookup still runs and still decides — this only means it usually finds the answer
		already in the lane's cache.
		"""

		# Imported here rather than at module level: the value services pull in the DocType
		# machinery, and a provider that cannot be imported without a database cannot be
		# checked by the contract tests.
		from datavault.api.values import prefetch_import_links

		pairs: dict[str, list[str]] = {}
		for row in rows or ():
			mapping = row if isinstance(row, Mapping) else {}
			for fieldname in VALUE_FIELDS:
				value = mapping.get(fieldname)
				if isinstance(value, str) and value:
					pairs.setdefault(fieldname, []).append(value)
		return prefetch_import_links(pairs)

	def import_row(self, importer, doc):
		# The standard parser has already mapped the provider's raw Data fields
		# into this dictionary. Unlike Link fields, they have not been converted
		# to specialized document IDs at this point.
		row = doc if isinstance(doc, Mapping) else {}
		import_type = _get(importer, "import_type", "") or ""
		target = None
		if import_type in (_UPDATE, _UPSERT):
			target = self._find_target(row, allow_missing=import_type == _UPSERT)

		if target:
			analysis = analyze_import_row(row, partial=True)
			complete_import_row(analysis, target["type"], target["stored_fields"])
			_invalid_row(analysis)
			result = update_import_entry(
				target["name"], data=_entry_data(analysis), values=_entry_values(analysis), full=False
			)
		else:
			analysis = analyze_import_row(row)
			_invalid_row(analysis)
			if (
				import_type not in (_UPDATE, _UPSERT)
				and analysis.entry_name
				and frappe.db.exists(PRIMARY_DOCTYPE, analysis.entry_name)
			):
				frappe.throw(
					_("Entry {0} already exists; use an update import to change it").format(
						analysis.entry_name
					),
					frappe.ValidationError,
				)
			result = create_import_entry(
				data=_entry_data(analysis), values=_entry_values(analysis), full=False
			)
		return _LazyDocument(result["name"]), _import_action(bool(target))


def import_datavault_file(file_path: str, import_type: str = "insert"):
	"""Run the same provider from a server-side CLI/background job.

	Interactive users should use Data Import so they can preview and skip rows.
	The Data Import permission check is deliberately performed before parsing.
	"""

	from datavault.import_runtime import DatavaultImporter

	import_types = {
		"insert": "Insert New Records",
		"insert new records": "Insert New Records",
		"update": "Update Existing Records",
		"update existing records": "Update Existing Records",
		"upsert": "Insert or Update Records",
		"insert or update records": "Insert or Update Records",
	}
	normalized_import_type = import_types.get(str(import_type).strip().casefold())
	if not normalized_import_type:
		frappe.throw(_("Invalid Datavault import type"), frappe.ValidationError)
	data_import = frappe.get_doc(
		{
			"doctype": "Data Import",
			"reference_doctype": PRIMARY_DOCTYPE,
			"import_type": normalized_import_type,
			"import_file": file_path,
		}
	)
	data_import.validate_doctype()
	importer = DatavaultImporter(
		PRIMARY_DOCTYPE,
		data_import=data_import,
		file_path=file_path,
		import_type=data_import.import_type,
		console=True,
	)
	data_import.set_payload_count(importer)
	importer.import_data()
	return importer
