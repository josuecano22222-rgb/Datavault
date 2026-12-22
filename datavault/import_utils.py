"""Spreadsheet-independent Datavault import analysis.

This module deliberately has no Frappe dependency. It canonicalizes Excel
headers, preserves password text, and infers one of the existing combination
types from the populated columns.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from datavault.datavault_config import (
	TYPE_FIELDS,
	VALUE_FIELDS,
	DatavaultValidationError,
	get_field_label,
	get_required_fields,
	get_visible_fields,
	normalize_value,
)
from datavault.translation import _


def _header_key(value: Any) -> str:
	return "".join(character for character in str(value or "").casefold() if character.isalnum())


_HEADER_ALIASES: dict[str, str] = {}
for _fieldname, _config in VALUE_FIELDS.items():
	for _alias in (_fieldname, _config[2], _config[3]):
		_HEADER_ALIASES[_header_key(_alias)] = _fieldname

_HEADER_ALIASES.update(
	{
		_header_key("Url Name"): "url_name",
		_header_key("URL Name"): "url_name",
		_header_key("Domain Name"): "domain_name",
		_header_key("Email Address"): "email_address",
		_header_key("Email"): "email_address",
		_header_key("Ipv4 OR Ipv6"): "ipv4_or_ipv6",
		_header_key("IPv4 OR IPv6"): "ipv4_or_ipv6",
		_header_key("IP Address"): "ipv4_or_ipv6",
		_header_key("IP"): "ipv4_or_ipv6",
		_header_key("Type"): "type",
		_header_key("Combination Type"): "type",
		_header_key("Naming Series"): "naming_series",
		_header_key("Entry ID"): "entry_name",
		_header_key("Datavault Entry ID"): "entry_name",
		_header_key("Entry Name"): "entry_name",
		_header_key("Name"): "name",
		_header_key("ID"): "name",
	}
)

_IGNORED_HEADERS = {
	"doctype",
	"owner",
	"creation",
	"modified",
	"modified_by",
	"docstatus",
	"idx",
	"parent",
	"parentfield",
	"parenttype",
	"__islocal",
	"__unsaved",
}
_IGNORED_HEADER_KEYS = {_header_key(header) for header in _IGNORED_HEADERS}

_TYPE_ALIASES: dict[str, str] = {}
for _combination_type in TYPE_FIELDS:
	_TYPE_ALIASES[_header_key(_combination_type)] = _combination_type
	_TYPE_ALIASES[_header_key(_combination_type.replace("_", " "))] = _combination_type


_CSV_ENCODING_OPTIONS = ("utf-8-sig", "utf-8", "windows-1250", "windows-1252")
_FORMULA_TRIGGER_CHARS = ("=", "+", "-", "@", "\t", "\r")


def _unescape_csv_formula_marker(value: str) -> str:
	"""Reverse Frappe's CSV display marker without stripping cell whitespace."""

	if value.startswith("'") and value.lstrip("'").startswith(_FORMULA_TRIGGER_CHARS):
		return value[1:]
	return value


def read_csv_rows(
	content: str | bytes,
	*,
	use_sniffer: bool = False,
	delimiter: str | None = None,
	delimiter_options: str | None = None,
) -> list[list[Any]]:
	"""Read CSV cells while preserving leading/trailing whitespace.

	Frappe's generic CSV reader calls ``strip()`` before returning cells.  That
	is unsuitable for Datavault passwords, whose whitespace is data.  This
	reader keeps the same encoding, delimiter, empty-cell, and formula-marker
	conventions but does not strip non-empty cells.  XLS/XLSX readers do not
	need this adapter because openpyxl/xlrd already return their cell values.
	"""

	if isinstance(content, bytes):
		for encoding in _CSV_ENCODING_OPTIONS:
			try:
				text = content.decode(encoding)
				break
			except UnicodeDecodeError:
				continue
		else:
			raise ValueError(_("Unknown CSV file encoding"))
	elif isinstance(content, str):
		text = content
	else:
		raise TypeError(_("CSV content must be text or bytes"))

	if delimiter is not None and len(delimiter) != 1:
		raise ValueError(_("CSV delimiter must be one character"))
	dialect = csv.get_dialect("excel")
	if delimiter:
		dialect = csv.excel()
		dialect.delimiter = delimiter
	elif use_sniffer:
		try:
			sample = "\n".join(text.splitlines(True)[:20])
			# DataImport.set_delimiters_flag uses this same default when sniffing
			# is enabled without an explicit candidate list.  Passing None here
			# would let the standard-library Sniffer choose arbitrary characters.
			sniffer_delimiters = delimiter_options or ",;\t|"
			dialect = csv.Sniffer().sniff(sample=sample, delimiters=sniffer_delimiters)
		except csv.Error:
			# Match Frappe's fallback to the normal Excel dialect when sniffing
			# cannot determine a delimiter.
			dialect = csv.get_dialect("excel")

	rows: list[list[Any]] = []
	for row in csv.reader(io.StringIO(text, newline=""), dialect=dialect):
		values: list[Any] = []
		for value in row:
			value = _unescape_csv_formula_marker(value)
			values.append(None if value == "" else value)
		rows.append(values)
	return rows


@dataclass
class ImportRowAnalysis:
	"""Safe, normalized information about one spreadsheet row."""

	combination_type: str | None = None
	values: dict[str, str] = field(default_factory=dict)
	present_fields: set[str] = field(default_factory=set)
	errors: list[str] = field(default_factory=list)
	notes: list[str] = field(default_factory=list)
	unsupported_columns: list[str] = field(default_factory=list)
	entry_name: str | None = None
	naming_series: str | None = None
	type_provided: bool = False


def canonical_header(header: Any) -> str | None:
	"""Return a canonical field key for an Excel header or field name."""

	if header is None or _header_key(header) in _IGNORED_HEADER_KEYS:
		return None
	return _HEADER_ALIASES.get(_header_key(header))


def canonical_combination_type(value: Any) -> str | None:
	"""Return a known type from either its key or a human-readable label."""

	if value is None or not str(value).strip():
		return None
	return _TYPE_ALIASES.get(_header_key(value))


def normalize_spreadsheet_cell(value: Any) -> Any:
	"""Keep numeric spreadsheet cells from acquiring a spurious ``.0`` suffix.

	XLS readers commonly return every numeric cell as a float.  Frappe's Row
	parser subsequently calls ``cstr``, so ``123.0`` would otherwise become the
	text ``"123.0"`` before Datavault's provider receives it.  Convert only
	integral floats here; literal strings (including passwords and a literal
	``"123.0"`` cell) are deliberately left unchanged.
	"""

	if isinstance(value, float) and value.is_integer():
		return int(value)
	return value


def coerce_excel_value(value: Any) -> Any:
	"""Convert Excel scalar values without stripping password whitespace."""

	value = normalize_spreadsheet_cell(value)
	if value is None:
		return ""
	if isinstance(value, bool):
		return "1" if value else "0"
	if isinstance(value, float) and value.is_integer():
		# Excel often stores phone numbers and numeric identifiers as floats.
		return str(int(value))
	if isinstance(value, (datetime, date)):
		return value.isoformat()
	if isinstance(value, str):
		return value
	return value


def _is_present(value: Any) -> bool:
	if value is None:
		return False
	if isinstance(value, str):
		return bool(value.strip())
	return True


def _combination_errors(combination_type: str, present_fields: set[str]) -> list[str]:
	required = set(get_required_fields(combination_type))
	visible = set(get_visible_fields(combination_type))
	errors = []
	for fieldname in VALUE_FIELDS:
		if fieldname in required and fieldname not in present_fields:
			errors.append(_("{0} is required").format(get_field_label(fieldname)))
		elif fieldname not in visible and fieldname in present_fields:
			errors.append(_("{0} is not valid for this type").format(get_field_label(fieldname)))
	return errors


def _infer_combination_type(present_fields: set[str]) -> tuple[str | None, list[str]]:
	"""Return the closest type and, when ambiguous, its closest candidates.

	Unknown is optional metadata and never participates in type inference. A
	complete row has distance zero. For incomplete rows, the closest type is
	still returned so the preview can explain exactly which fields are missing
	or irrelevant; ties are reported instead of guessing.
	"""

	present = set(present_fields) - {"unknown"}
	if not present:
		return None, []
	ranked = []
	for combination_type, required_fields in TYPE_FIELDS.items():
		required = set(required_fields)
		missing = required - present
		extra = present - required
		ranked.append(
			(
				len(missing) + len(extra),
				len(extra),
				len(missing),
				combination_type,
			)
		)
	ranked.sort()
	best_key = ranked[0][:3]
	best = [item for item in ranked if item[:3] == best_key]
	if len(best) == 1:
		return best[0][3], []
	return None, [item[3] for item in best]


def complete_import_row(analysis: ImportRowAnalysis, entry_type: str | None, stored_fields: set[str]) -> None:
	"""Settle the type of a partial row, given the Entry that it updates.

	Values missing from the row are kept, so without an explicit type the result covers
	the stored fields and the new ones together.
	"""

	if analysis.type_provided:
		if analysis.combination_type:
			visible = set(get_visible_fields(analysis.combination_type))
			present = analysis.present_fields | (stored_fields & visible)
			analysis.errors.extend(_combination_errors(analysis.combination_type, present))
		return
	if entry_type in TYPE_FIELDS and analysis.present_fields <= set(get_visible_fields(entry_type)):
		analysis.combination_type = entry_type
		return
	analysis.combination_type, _candidates = _infer_combination_type(stored_fields | analysis.present_fields)


def analyze_import_row(raw: Mapping[str, Any], *, partial: bool = False) -> ImportRowAnalysis:
	"""Analyze one row without performing database writes.

	``partial`` accepts a row that lists only some values of an existing Entry. Its type
	is then left open unless stated, and completeness is not checked.

	Errors contain field labels and type names only, never cell values. This is
	important because a cell may contain a password.
	"""

	if not isinstance(raw, Mapping):
		return ImportRowAnalysis(errors=[_("Each import row must be an object")])

	analysis = ImportRowAnalysis()
	canonical: dict[str, Any] = {}
	duplicates: set[str] = set()
	for header, value in raw.items():
		if _header_key(header) in _IGNORED_HEADER_KEYS:
			continue
		fieldname = canonical_header(header)
		if not fieldname:
			analysis.unsupported_columns.append(str(header))
			continue
		if fieldname in canonical:
			duplicates.add(fieldname)
			continue
		canonical[fieldname] = value

	for column in analysis.unsupported_columns:
		analysis.errors.append(_("Unsupported column: {0}").format(column))
	for fieldname in sorted(duplicates):
		label = (
			get_field_label(fieldname) if fieldname in VALUE_FIELDS else fieldname.replace("_", " ").title()
		)
		analysis.errors.append(_("Duplicate column for {0}").format(label))

	for fieldname in VALUE_FIELDS:
		raw_value = canonical.get(fieldname)
		if _is_present(raw_value):
			analysis.present_fields.add(fieldname)
		try:
			analysis.values[fieldname] = normalize_value(fieldname, coerce_excel_value(raw_value))
		except DatavaultValidationError as exc:
			# normalize_value intentionally does not interpolate the cell value.
			analysis.errors.append(str(exc))
			analysis.values[fieldname] = ""

	explicit_type = canonical.get("type")
	analysis.type_provided = _is_present(explicit_type)
	if analysis.type_provided:
		analysis.combination_type = canonical_combination_type(coerce_excel_value(explicit_type))
		if not analysis.combination_type:
			analysis.errors.append(_("Select a valid Datavault combination type"))

	analysis.entry_name = str(coerce_excel_value(canonical.get("entry_name")) or "").strip() or None
	# Frappe maps its own ID header to ``name``. Native templates contain both columns.
	generic_id = str(coerce_excel_value(canonical.get("name")) or "").strip() or None
	if generic_id and analysis.entry_name and generic_id != analysis.entry_name:
		analysis.errors.append(_("Generic ID and Entry ID must match"))
	analysis.entry_name = analysis.entry_name or generic_id
	analysis.naming_series = str(coerce_excel_value(canonical.get("naming_series")) or "").strip() or None

	if partial:
		return analysis

	if not analysis.type_provided:
		analysis.combination_type, candidates = _infer_combination_type(analysis.present_fields)
		if analysis.combination_type:
			analysis.notes.append(_("Inferred Datavault type: {0}").format(analysis.combination_type))
		elif candidates:
			analysis.errors.append(
				_("Could not determine a unique Datavault type; closest types: {0}").format(
					", ".join(candidates)
				)
			)
		elif not (analysis.present_fields - {"unknown"}):
			analysis.errors.append(_("At least one value is required to determine the Datavault type"))

	if analysis.combination_type:
		analysis.errors.extend(_combination_errors(analysis.combination_type, analysis.present_fields))
		if not analysis.type_provided and analysis.errors:
			analysis.notes.append(_("Review the highlighted fields before importing this row"))

	return analysis
