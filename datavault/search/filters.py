"""Validated structured filters for Datavault search and export.

The browser filter builder and API clients use the same small, explicit format.
This module has no Frappe dependency so its validation can be tested without a
bench. SQL generation lives in :mod:`datavault.search.engine`.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from datavault.datavault_config import (
	FIELD_ALIASES,
	TYPE_FIELDS,
	VALUE_FIELDS,
	DatavaultValidationError,
	is_storable,
)
from datavault.translation import _

MAX_FILTER_DEPTH = 6
MAX_FILTER_CONDITIONS = 100
MAX_FILTER_VALUES = 200
MAX_FILTER_VALUE_LENGTH = 500

PRIMARY_TEXT_FIELDS = frozenset({"name", "type", "naming_series"})
DATE_FIELDS = frozenset({"creation", "modified"})
PRIMARY_FIELDS = PRIMARY_TEXT_FIELDS | DATE_FIELDS | {"docstatus"}

TEXT_OPERATORS = frozenset({"contains", "exact", "starts_with", "ends_with", "in"})
DATE_OPERATORS = frozenset({"between", "on_or_after", "on_or_before"})
EMPTY_OPERATORS = frozenset({"is_empty", "is_not_empty"})
STATUS_OPERATORS = frozenset({"exact", "in"})

_OPERATOR_ALIASES = {
	"partial": "contains",
	"contains": "contains",
	"equals": "exact",
	"exact": "exact",
	"prefix": "starts_with",
	"starts_with": "starts_with",
	"suffix": "ends_with",
	"ends_with": "ends_with",
	"in": "in",
	"empty": "is_empty",
	"is_empty": "is_empty",
	"not_empty": "is_not_empty",
	"is_not_empty": "is_not_empty",
	"between": "between",
	"after": "on_or_after",
	"on_or_after": "on_or_after",
	"before": "on_or_before",
	"on_or_before": "on_or_before",
}
_FIELD_ALIASES = {
	"id": "name",
	"entry id": "name",
	"entry_id": "name",
	"entry name": "name",
	"created": "creation",
	"updated": "modified",
}


class FilterValidationError(DatavaultValidationError):
	"""A safe validation error that never includes a filter value."""


@dataclass(frozen=True)
class FilterCondition:
	field: str
	operator: str
	value: Any = None


@dataclass(frozen=True)
class FilterGroup:
	match: str = "all"
	negate: bool = False
	conditions: tuple[FilterCondition, ...] = ()
	groups: tuple[FilterGroup, ...] = ()


def filter_field_definitions() -> list[dict[str, Any]]:
	"""Return field metadata shared by the API and Vue filter builder."""

	fields = [
		{"fieldname": "name", "label": "Entry ID", "kind": "text"},
		{"fieldname": "type", "label": "Combination type", "kind": "type"},
		{"fieldname": "naming_series", "label": "Naming series", "kind": "text"},
		{"fieldname": "creation", "label": "Created", "kind": "date"},
		{"fieldname": "modified", "label": "Modified", "kind": "date"},
		{"fieldname": "docstatus", "label": "Record status", "kind": "status"},
	]
	for fieldname, config in VALUE_FIELDS.items():
		fields.append(
			{
				"fieldname": fieldname,
				"label": config[3],
				"kind": "text",
				"doctype": config[0],
				"value_field": config[1],
				"alias": config[2],
			}
		)
	return fields


def operators_for_kind(kind: str) -> list[str]:
	"""Return operators offered for a filter field kind in a stable order."""

	if kind == "date":
		return ["between", "on_or_after", "on_or_before", "is_empty", "is_not_empty"]
	if kind == "status":
		return ["exact", "in", "is_empty", "is_not_empty"]
	return ["contains", "exact", "starts_with", "ends_with", "in", "is_empty", "is_not_empty"]


def _normalize_field(value: Any) -> str:
	if not isinstance(value, str) or not value.strip():
		raise FilterValidationError(_("Select a field for the filter"))
	key = value.strip().lower()
	key = _FIELD_ALIASES.get(key, key)
	if key in FIELD_ALIASES:
		return FIELD_ALIASES[key]
	if key in PRIMARY_FIELDS:
		return key
	raise FilterValidationError(_("The filter contains an unsupported field"))


def _normalize_operator(value: Any) -> str:
	if not isinstance(value, str):
		raise FilterValidationError(_("Select a valid filter operator"))
	operator = _OPERATOR_ALIASES.get(value.strip().lower())
	if not operator:
		raise FilterValidationError(_("The filter contains an unsupported operator"))
	return operator


def _scalar(value: Any, fieldname: str) -> str:
	if value is None or isinstance(value, (dict, list, tuple, set)):
		raise FilterValidationError(_("Filter values must be scalar"))
	if isinstance(value, bool):
		value = "1" if value else "0"
	text = str(value)
	if fieldname != "password":
		text = text.strip()
	if not text.strip():
		raise FilterValidationError(_("Filter values cannot be empty"))
	if not is_storable(text):
		raise FilterValidationError(_("The search text contains a character that cannot be stored"))
	if len(text) > MAX_FILTER_VALUE_LENGTH:
		raise FilterValidationError(_("A filter value is too long"))
	return text


def _list_value(value: Any, fieldname: str) -> tuple[str, ...]:
	if isinstance(value, str):
		text = value.strip()
		if text.startswith("["):
			try:
				value = json.loads(text)
			except (TypeError, ValueError):
				raise FilterValidationError(_("Invalid multi-value filter")) from None
		else:
			value = [part.strip() for part in value.split(",") if part.strip()]
	if not isinstance(value, (list, tuple, set)):
		value = [value]
	if not value or len(value) > MAX_FILTER_VALUES:
		raise FilterValidationError(_("Multi-value filters need between 1 and 200 values"))
	return tuple(_scalar(item, fieldname) for item in value)


def _date_scalar(value: Any, fieldname: str) -> str:
	text = _scalar(value, fieldname)
	try:
		if len(text) == 10:
			datetime.strptime(text, "%Y-%m-%d")
		else:
			datetime.fromisoformat(text.replace("Z", "+00:00"))
	except ValueError:
		raise FilterValidationError(_("Enter a valid date filter")) from None
	return text


def _validate_field_operator(fieldname: str, operator: str) -> None:
	if fieldname in DATE_FIELDS:
		allowed = DATE_OPERATORS | EMPTY_OPERATORS
	elif fieldname == "docstatus":
		allowed = STATUS_OPERATORS | EMPTY_OPERATORS
	else:
		allowed = TEXT_OPERATORS | EMPTY_OPERATORS
	if operator not in allowed:
		raise FilterValidationError(_("The operator is not valid for this field"))


def _normalize_condition(raw: Any) -> FilterCondition | None:
	if not isinstance(raw, dict):
		raise FilterValidationError(_("Every filter condition must be an object"))
	fieldname = _normalize_field(raw.get("field"))
	operator = _normalize_operator(raw.get("operator", raw.get("op")))
	_validate_field_operator(fieldname, operator)
	value = raw.get("value")
	if operator in EMPTY_OPERATORS:
		if value not in (None, ""):
			raise FilterValidationError(_("Empty filters do not take a value"))
		return FilterCondition(fieldname, operator)
	if operator == "in":
		values = _list_value(value, fieldname)
		if fieldname == "type" and any(item not in TYPE_FIELDS for item in values):
			raise FilterValidationError(_("The filter contains an invalid combination type"))
		if fieldname == "docstatus":
			try:
				values = tuple(str(int(item)) for item in values)
			except (TypeError, ValueError):
				raise FilterValidationError(_("Invalid record status filter")) from None
			if any(item not in {"0", "1", "2"} for item in values):
				raise FilterValidationError(_("Invalid record status filter"))
		return FilterCondition(fieldname, operator, values)
	if operator == "between":
		if isinstance(value, dict):
			value = [value.get("from"), value.get("to")]
		if not isinstance(value, (list, tuple)) or len(value) != 2:
			raise FilterValidationError(_("A date range needs start and end values"))
		return FilterCondition(
			fieldname,
			operator,
			(_date_scalar(value[0], fieldname), _date_scalar(value[1], fieldname)),
		)
	if fieldname in DATE_FIELDS:
		return FilterCondition(fieldname, operator, _date_scalar(value, fieldname))
	if fieldname == "docstatus":
		try:
			status = str(int(_scalar(value, fieldname)))
		except (TypeError, ValueError):
			raise FilterValidationError(_("Invalid record status filter")) from None
		if status not in {"0", "1", "2"}:
			raise FilterValidationError(_("Invalid record status filter"))
		return FilterCondition(fieldname, operator, status)
	normalized = _scalar(value, fieldname)
	if fieldname == "type" and operator == "exact" and normalized not in TYPE_FIELDS:
		raise FilterValidationError(_("The filter contains an invalid combination type"))
	return FilterCondition(fieldname, operator, normalized)


def _parse_group(raw: Any, depth: int, counter: list[int]) -> FilterGroup | None:
	if depth > MAX_FILTER_DEPTH:
		raise FilterValidationError(_("The filter nesting is too deep"))
	if not isinstance(raw, dict):
		raise FilterValidationError(_("Every filter group must be an object"))
	match = raw.get("match", raw.get("logic", "all"))
	if match not in {"all", "any"}:
		raise FilterValidationError(_("Filter groups must use all or any"))
	negate = raw.get("negate", raw.get("not", False))
	if not isinstance(negate, bool):
		raise FilterValidationError(_("Filter group negation must be true or false"))
	raw_conditions = raw.get("conditions", [])
	raw_groups = raw.get("groups", [])
	if raw_conditions is None:
		raw_conditions = []
	if raw_groups is None:
		raw_groups = []
	if not isinstance(raw_conditions, (list, tuple)) or not isinstance(raw_groups, (list, tuple)):
		raise FilterValidationError(_("Filter conditions and groups must be lists"))
	counter[0] += len(raw_conditions)
	if counter[0] > MAX_FILTER_CONDITIONS:
		raise FilterValidationError(_("The filter contains too many conditions"))
	conditions = tuple(
		condition for item in raw_conditions if (condition := _normalize_condition(item)) is not None
	)
	groups = tuple(
		group for item in raw_groups if (group := _parse_group(item, depth + 1, counter)) is not None
	)
	if not conditions and not groups:
		return None
	return FilterGroup(match=match, negate=negate, conditions=conditions, groups=groups)


def parse_filter_groups(value: Any) -> FilterGroup | None:
	"""Parse and validate a structured filter root.

	``value`` may be a dictionary, a JSON string, a list of conditions, an
	already parsed :class:`FilterGroup`, or empty. Empty roots return ``None``.
	"""

	if value is None or value == "":
		return None
	if isinstance(value, FilterGroup):
		return value
	if isinstance(value, str):
		if len(value) > 100000:
			raise FilterValidationError(_("The structured filter is too large"))
		try:
			value = json.loads(value)
		except (TypeError, ValueError):
			raise FilterValidationError(_("Invalid structured filter JSON")) from None
	if isinstance(value, list):
		value = {"conditions": value}
	if not isinstance(value, dict):
		raise FilterValidationError(_("Invalid structured filter"))
	return _parse_group(value, 1, [0])
