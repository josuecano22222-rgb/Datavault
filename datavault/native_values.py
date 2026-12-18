"""Permission-aware resolution of Entry Link values for native Frappe views.

The native Data Import and report exporters query SQL directly.  A SQL join to a
Link target is not, by itself, a Datavault authorization decision: a user can
have DocType-level read access while a particular target record is hidden by
user permissions or sharing.  These helpers therefore fetch Link IDs through
the native query first and resolve the target values through ``frappe.get_list``,
which applies Frappe's normal record and field permissions.

No function in this module uses ``ignore_permissions``.  Values are returned
verbatim; in particular, password whitespace is never stripped or normalized.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

import frappe
from frappe.model import get_permitted_fields

from datavault.datavault_config import PRIMARY_DOCTYPE, VALUE_FIELDS

_BATCH_SIZE = 200


def _permitted_fields(doctype: str) -> set[str]:
	"""Return readable fieldnames, failing closed if metadata is unavailable."""

	try:
		return set(get_permitted_fields(doctype, permission_type="read"))
	except (AttributeError, KeyError, TypeError, frappe.PermissionError):
		return set()


def permitted_fields(doctype: str) -> set[str]:
	"""Public metadata boundary for callers building permission-aware queries."""

	return _permitted_fields(doctype)


def can_read_value(fieldname: str) -> bool:
	"""Return whether the current user may read a specialized value field."""

	if fieldname not in VALUE_FIELDS:
		return False
	doctype, value_field, _, _ = VALUE_FIELDS[fieldname]
	if not frappe.has_permission(doctype, ptype="read"):
		return False
	return value_field in _permitted_fields(doctype)


def can_read_entry_field(fieldname: str) -> bool:
	"""Check DocType and field-level read access to an Entry Link field."""

	if fieldname not in VALUE_FIELDS:
		return False
	if not frappe.has_permission(PRIMARY_DOCTYPE, ptype="read"):
		return False
	return fieldname in _permitted_fields(PRIMARY_DOCTYPE)


def can_read_entry_value(fieldname: str) -> bool:
	"""Check both the Entry Link field and its specialized target value."""

	return can_read_entry_field(fieldname) and can_read_value(fieldname)


def readable_entry_value_fields() -> tuple[str, ...]:
	"""Return value fields whose Entry and target columns are both readable."""

	return tuple(fieldname for fieldname in VALUE_FIELDS if can_read_entry_value(fieldname))


def permitted_entry_fields(fieldnames: Iterable[str]) -> tuple[str, ...]:
	"""Return only requested Entry fields readable at field level."""

	permitted = _permitted_fields(PRIMARY_DOCTYPE)
	return tuple(fieldname for fieldname in fieldnames if fieldname in permitted)


def permitted_export_fields(export_fields: Any) -> Any:
	"""Remove specialized columns the current user cannot read at field level.

	The input is copied rather than mutated because Frappe's caller may reuse its
	field mapping for a second export.  Non-Datavault groups and ordinary primary
	fields are left untouched.  Record-level restrictions are handled later by
	:func:`resolve_entry_rows`, which blanks only the affected values.
	"""

	if not isinstance(export_fields, Mapping):
		return export_fields
	result = {}
	for group, fields in export_fields.items():
		if group == PRIMARY_DOCTYPE and isinstance(fields, (list, tuple)):
			result[group] = [
				fieldname
				for fieldname in fields
				if fieldname not in VALUE_FIELDS or can_read_entry_value(fieldname)
			]
		else:
			result[group] = fields
	return result


def _get(row: Any, key: str, default: Any = None) -> Any:
	if isinstance(row, Mapping):
		return row.get(key, default)
	return getattr(row, key, default)


def _has(row: Any, key: str) -> bool:
	if isinstance(row, Mapping):
		return key in row
	try:
		return key in row.keys()
	except (AttributeError, TypeError):
		return hasattr(row, key)


def _names(names: Iterable[Any]) -> list[str]:
	"""Return unique, non-empty Link names without coercing secret values."""

	result = []
	seen = set()
	for name in names:
		if name is None:
			continue
		name = str(name)
		if name and name not in seen:
			seen.add(name)
			result.append(name)
	return result


def resolve_link_values(fieldname: str, names: Iterable[Any]) -> dict[str, Any]:
	"""Return ``{link_name: raw_value}`` for an authorized Entry value.

	Both the Entry Link field and the specialized target field/record must be
	readable.  A missing entry in the returned mapping means that the record is
	absent, inaccessible, or either field is not readable.  Callers should render
	those cases as an empty value rather than falling back to the opaque Link name.
	"""

	if fieldname not in VALUE_FIELDS or not can_read_entry_value(fieldname):
		return {}
	names = _names(names)
	if not names:
		return {}

	doctype, value_field, _, _ = VALUE_FIELDS[fieldname]
	values: dict[str, Any] = {}
	for start in range(0, len(names), _BATCH_SIZE):
		chunk = names[start : start + _BATCH_SIZE]
		try:
			rows = frappe.get_list(
				doctype,
				fields=["name", value_field],
				filters={"name": ["in", chunk]},
				limit_page_length=len(chunk),
			)
		except frappe.PermissionError:
			# A permission hook can reject a whole batch.  Fail closed for this
			# batch without hiding unrelated database/programming errors.
			continue
		wanted = set(chunk)
		for row in rows or []:
			name = _get(row, "name")
			if name not in wanted or not _has(row, value_field):
				continue
			# Do not normalize the value.  Password leading/trailing whitespace
			# is part of the plaintext value and must survive every native path.
			values[str(name)] = _get(row, value_field)
	return values


def resolve_entry_rows(rows: Iterable[Any], fieldnames: Iterable[str] | None = None) -> list[dict]:
	"""Replace Entry Link IDs in dictionaries with permission-checked values.

	The input rows must contain the Entry Link fieldnames.  The returned rows are
	new dictionaries, leaving the query results untouched.  Inaccessible values
	are set to ``None`` and marked with ``<field>_unauthorized`` for callers that
	want to explain the omission; no Link name is ever used as a value fallback.
	"""

	result = [dict(row) for row in rows]
	selected = tuple(dict.fromkeys(VALUE_FIELDS if fieldnames is None else fieldnames))
	for fieldname in selected:
		if fieldname not in VALUE_FIELDS:
			continue
		# Checking only the target DocType is insufficient here: the Entry Link
		# column itself may be hidden by field-level permissions.  Never query or
		# return its stored identifier when either side of the Link is unreadable.
		readable = can_read_entry_value(fieldname)
		names = [row.get(fieldname) for row in result if row.get(fieldname)] if readable else []
		values = resolve_link_values(fieldname, names) if readable else {}
		for row in result:
			link = row.get(fieldname)
			row.pop(f"{fieldname}_unauthorized", None)
			if not link:
				row[fieldname] = None
				row.pop(f"{fieldname}_name", None)
				continue
			if readable and str(link) in values:
				row[fieldname] = values[str(link)]
				row[f"{fieldname}_name"] = link
			else:
				row[fieldname] = None
				row.pop(f"{fieldname}_name", None)
				row[f"{fieldname}_unauthorized"] = True
	return result
