"""Spreadsheet-independent Datavault import analysis.

This module deliberately has no Frappe dependency. It canonicalizes Excel
headers, preserves password text, and infers one of the existing combination
types from the populated columns.
"""

from __future__ import annotations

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
}
_IGNORED_HEADER_KEYS = {_header_key(header) for header in _IGNORED_HEADERS}

_TYPE_ALIASES: dict[str, str] = {}
for _combination_type in TYPE_FIELDS:
	_TYPE_ALIASES[_header_key(_combination_type)] = _combination_type
	_TYPE_ALIASES[_header_key(_combination_type.replace("_", " "))] = _combination_type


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


def coerce_excel_value(value: Any) -> Any:
	"""Convert Excel scalar values without stripping password whitespace."""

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
			errors.append(f"{get_field_label(fieldname)} is required")
		elif fieldname not in visible and fieldname in present_fields:
			errors.append(f"{get_field_label(fieldname)} is not valid for this type")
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


def analyze_import_row(raw: Mapping[str, Any]) -> ImportRowAnalysis:
	"""Analyze one row without performing database writes.

	Errors contain field labels and type names only, never cell values. This is
	important because a cell may contain a password.
	"""

	if not isinstance(raw, Mapping):
		return ImportRowAnalysis(errors=["Each import row must be an object"])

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
		analysis.errors.append(f"Unsupported column: {column}")
	for fieldname in sorted(duplicates):
		label = get_field_label(fieldname) if fieldname in VALUE_FIELDS else fieldname.replace("_", " ").title()
		analysis.errors.append(f"Duplicate column for {label}")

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
			analysis.errors.append("Select a valid Datavault combination type")

	analysis.entry_name = str(coerce_excel_value(canonical.get("entry_name")) or "").strip() or None
	# ``name`` is accepted by the standalone analyzer for callers that already
	# have an Entry ID. The Frappe provider exposes Entry ID explicitly because
	# its generic ID column is reserved by the standard importer.
	if not analysis.entry_name and canonical.get("name") not in (None, ""):
		analysis.entry_name = str(coerce_excel_value(canonical["name"])).strip() or None
	analysis.naming_series = str(coerce_excel_value(canonical.get("naming_series")) or "").strip() or None

	if not analysis.type_provided:
		analysis.combination_type, candidates = _infer_combination_type(analysis.present_fields)
		if analysis.combination_type:
			analysis.notes.append(f"Inferred Datavault type: {analysis.combination_type}")
		elif candidates:
			analysis.errors.append(
				"Could not determine a unique Datavault type; closest types: " + ", ".join(candidates)
			)
		elif not (analysis.present_fields - {"unknown"}):
			analysis.errors.append("At least one value is required to determine the Datavault type")

	if analysis.combination_type:
		analysis.errors.extend(_combination_errors(analysis.combination_type, analysis.present_fields))
		if not analysis.type_provided and analysis.errors:
			analysis.notes.append("Review the highlighted fields before importing this row")

	return analysis
