"""Whitelisted search APIs for the Datavault custom page and integrations."""

from __future__ import annotations

import json
from typing import Any

import frappe

from datavault.api.security import is_true, require_authentication, require_permission
from datavault.datavault_config import (
	FIELD_ALIASES,
	PRIMARY_DOCTYPE,
	SEARCH_MODES,
	TYPE_FIELDS,
	VALUE_FIELDS,
	DatavaultValidationError,
	get_required_fields,
	get_type_mapping,
	public_value_metadata,
)
from datavault.native_values import (
	can_read_entry_value,
	permitted_entry_fields,
	readable_entry_value_fields,
)
from datavault.search.engine import SearchEngine, execute_search, naming_series_options
from datavault.search.filters import (
	MAX_FILTER_CONDITIONS,
	MAX_FILTER_DEPTH,
	filter_field_definitions,
	operators_for_kind,
)
from datavault.search_query import SearchNode, parse_query
from datavault.translation import _

_ALLOWED_FILTERS = {
	"combination_type",
	"type",
	"naming_series",
	"creation_from",
	"creation_to",
	"modified_from",
	"modified_to",
	"docstatus",
}


def _dict(value: Any, label: str) -> dict:
	if value is None or value == "":
		return {}
	if isinstance(value, str):
		try:
			value = json.loads(value)
		except (TypeError, ValueError):
			frappe.throw(_("{0} must be a JSON object").format(label), frappe.ValidationError)
	if not isinstance(value, dict):
		frappe.throw(_("{0} must be an object").format(label), frappe.ValidationError)
	return value


def _filters(value: Any) -> dict:
	filters = _dict(value, "Filters")
	if set(filters) - _ALLOWED_FILTERS:
		frappe.throw(_("The advanced filters contain unsupported fields"), frappe.ValidationError)
	return filters


def _sort(value: Any) -> list[dict[str, str]] | None:
	if value is None or value == "":
		return None
	if isinstance(value, str):
		try:
			value = json.loads(value)
		except (TypeError, ValueError):
			frappe.throw(_("Invalid sort specification"), frappe.ValidationError)
	return value


def _search(
	query: str = "",
	*,
	mode: str = "partial",
	scope: Any = "all",
	scopes: Any = None,
	types: Any = None,
	filters: Any = None,
	include_password: bool = False,
	sort: Any = None,
	page: int = 1,
	page_size: int = 25,
	exclude_query: str = "",
	root: SearchNode | None = None,
	count_only: bool = False,
	filter_groups: Any = None,
	exact_total: Any = True,
) -> dict:
	require_authentication()
	return execute_search(
		query or "",
		mode=mode,
		scopes=scopes if scopes is not None else scope,
		types=types,
		filters=_filters(filters),
		include_password=include_password,
		sort=_sort(sort),
		page=page,
		page_size=page_size,
		exclude_query=exclude_query or "",
		root=root,
		count_only=count_only,
		filter_groups=filter_groups,
		exact_total=is_true(exact_total),
	)


@frappe.whitelist(methods=["POST"])
def global_search(
	query: str = "",
	mode: str = "partial",
	scope: Any = "all",
	scopes: Any = None,
	types: Any = None,
	filters: Any = None,
	include_password: bool = False,
	sort: Any = None,
	page: int = 1,
	page_size: int = 25,
	exclude_query: str = "",
	filter_groups: Any = None,
	exact_total: bool = True,
):
	"""Search all authorized information types with server-side pagination."""

	return _search(
		query,
		mode=mode,
		scope=scope,
		scopes=scopes,
		types=types,
		filters=filters,
		include_password=include_password,
		sort=sort,
		page=page,
		page_size=page_size,
		exclude_query=exclude_query,
		filter_groups=filter_groups,
		exact_total=exact_total,
	)


@frappe.whitelist(methods=["POST"])
def exact_search(
	query: str = "",
	scope: Any = "all",
	scopes: Any = None,
	types: Any = None,
	filters: Any = None,
	include_password: bool = False,
	sort: Any = None,
	page: int = 1,
	page_size: int = 25,
	exclude_query: str = "",
	filter_groups: Any = None,
	exact_total: bool = True,
):
	"""Exact-match variant of :func:`global_search`.

	Parameters are explicit because Frappe passes request metadata such as ``cmd``
	to any whitelisted function that accepts ``**kwargs``.
	"""

	return _search(
		query,
		mode="exact",
		scope=scope,
		scopes=scopes,
		types=types,
		filters=filters,
		include_password=include_password,
		sort=sort,
		page=page,
		page_size=page_size,
		exclude_query=exclude_query,
		filter_groups=filter_groups,
		exact_total=exact_total,
	)


@frappe.whitelist(methods=["POST"])
def advanced_search(
	query: str = "",
	mode: str = "partial",
	scope: Any = "all",
	scopes: Any = None,
	types: Any = None,
	filters: Any = None,
	include_password: bool = False,
	sort: Any = None,
	page: int = 1,
	page_size: int = 25,
	exclude_query: str = "",
	filter_groups: Any = None,
	exact_total: bool = True,
):
	"""Search with advanced filters and an optional exclusion expression.

	With ``exact_total=0`` counting stops at 1,000 matches, or later on deep pages. ``total_is_exact`` is then
	false and ``total`` is a minimum. Exact totals take long for very common terms.
	"""

	return _search(
		query,
		mode=mode,
		scope=scope,
		scopes=scopes,
		types=types,
		filters=filters,
		include_password=include_password,
		sort=sort,
		page=page,
		page_size=page_size,
		exclude_query=exclude_query,
		filter_groups=filter_groups,
		exact_total=exact_total,
	)


@frappe.whitelist(methods=["POST"])
def combination_search(
	combination_type: str,
	values: Any,
	mode: str = "exact",
	scope: Any = "all",
	scopes: Any = None,
	types: Any = None,
	filters: Any = None,
	include_password: bool = False,
	sort: Any = None,
	page: int = 1,
	page_size: int = 25,
	filter_groups: Any = None,
	exact_total: bool = True,
):
	"""Search for a complete existing combination type using structured values."""

	if combination_type not in TYPE_FIELDS:
		frappe.throw(_("Select a valid combination type"), frappe.ValidationError)
	values = _dict(values, "Combination values")
	normalized: dict[str, str] = {}
	for key, value in values.items():
		fieldname = FIELD_ALIASES.get(str(key).lower(), FIELD_ALIASES.get(key))
		if not fieldname:
			frappe.throw(_("The combination contains an unsupported field"), frappe.ValidationError)
		normalized[fieldname] = "" if value is None else str(value)
	required = get_required_fields(combination_type)
	if set(normalized) != set(required):
		frappe.throw(
			_("Provide exactly the values required by this combination type"), frappe.ValidationError
		)
	if any(not normalized[field].strip() for field in required):
		frappe.throw(_("Combination values cannot be empty"), frappe.ValidationError)
	root = SearchNode(
		"and",
		children=tuple(SearchNode("term", field=field, value=normalized[field]) for field in required),
	)
	return _search(
		mode=mode,
		scope=scope,
		scopes=scopes,
		types=types,
		filters=filters,
		include_password=include_password,
		sort=sort,
		page=page,
		page_size=page_size,
		root=root,
		filter_groups=filter_groups,
		exact_total=exact_total,
	)


@frappe.whitelist(methods=["POST"])
def get_result_count(
	query: str = "",
	mode: str = "partial",
	scope: Any = "all",
	scopes: Any = None,
	types: Any = None,
	filters: Any = None,
	exclude_query: str = "",
	filter_groups: Any = None,
):
	"""Return an accurate filtered count without loading a result page."""

	return _search(
		query,
		mode=mode,
		scope=scope,
		scopes=scopes,
		types=types,
		filters=filters,
		exclude_query=exclude_query,
		filter_groups=filter_groups,
		count_only=True,
	)


_SAFE_PLAN_FIELDS = {
	"select_type",
	"table",
	"type",
	"possible_keys",
	"key",
	"key_len",
	"rows",
	"filtered",
	"node type",
	"relation name",
	"index name",
	"access type",
	"partition",
	"plan rows",
	"total cost",
	"depth",
}


def _redact_plan_row(row: dict) -> dict:
	"""Keep structural plan metadata while removing constants and expressions."""

	redacted = {}
	for key, value in row.items():
		if isinstance(value, str) and str(key).lower() not in _SAFE_PLAN_FIELDS:
			redacted[key] = "[redacted]"
		else:
			redacted[key] = value
	return redacted


@frappe.whitelist(methods=["POST"])
def explain_search(
	query: str = "",
	mode: str = "partial",
	scope: Any = "all",
	scopes: Any = None,
	types: Any = None,
	filters: Any = None,
	include_password: bool = False,
	filter_groups: Any = None,
):
	"""Return a query plan for System Managers; never return search values."""

	require_authentication()
	if "System Manager" not in frappe.get_roles():
		frappe.throw(_("Query plan inspection requires System Manager"), frappe.PermissionError)
	try:
		root = parse_query(query) if query and query.strip() else None
	except DatavaultValidationError as exc:
		frappe.throw(str(exc), frappe.ValidationError)
	engine = SearchEngine(
		root,
		mode=mode,
		scopes=scopes if scopes is not None else scope,
		types=types,
		filters=_filters(filters),
		include_password=True,
		filter_groups=filter_groups,
	)
	return {"plan": [_redact_plan_row(row) for row in engine.explain()]}


@frappe.whitelist()
def get_search_metadata():
	"""Return UI metadata for the plaintext Datavault search."""

	require_authentication()
	require_permission(PRIMARY_DOCTYPE, "read")
	naming_series = naming_series_options()
	fields = public_value_metadata()
	for field in fields:
		field["can_read"] = can_read_entry_value(field["fieldname"])
	permissions = {field["fieldname"]: field["can_read"] for field in fields}
	filter_fields = filter_field_definitions()
	for field in filter_fields:
		field["can_read"] = permissions.get(field["fieldname"], True)
		field["operators"] = operators_for_kind(field["kind"])
		if field["fieldname"] == "type":
			field["options"] = list(TYPE_FIELDS)
		if field["fieldname"] == "naming_series":
			field["options"] = naming_series
	return {
		"types": list(get_type_mapping()),
		"fields": fields,
		"modes": list(SEARCH_MODES),
		"scopes": ["all", *(config[2] for config in VALUE_FIELDS.values())],
		"naming_series": naming_series,
		"record_status_field": "docstatus",
		"max_page_size": 200,
		"default_page_size": 25,
		"password_storage": "Plain text",
		"filter_fields": filter_fields,
		"max_filter_conditions": MAX_FILTER_CONDITIONS,
		"max_filter_depth": MAX_FILTER_DEPTH,
	}


@frappe.whitelist()
def get_associated_values(entry_names: Any, include_password: bool = False):
	"""Batch-fetch associated values for a bounded set of permitted entries."""

	require_authentication()
	require_permission(PRIMARY_DOCTYPE, "read")
	if isinstance(entry_names, str):
		try:
			entry_names = json.loads(entry_names)
		except (TypeError, ValueError):
			frappe.throw(_("Invalid entry selection"), frappe.ValidationError)
	if not isinstance(entry_names, (list, tuple)) or not entry_names or len(entry_names) > 200:
		frappe.throw(_("Select between 1 and 200 entries"), frappe.ValidationError)
	names = [str(name) for name in entry_names]
	fields = [
		*permitted_entry_fields(("name", "type", "naming_series")),
		*readable_entry_value_fields(),
	]
	rows = frappe.get_list(
		PRIMARY_DOCTYPE,
		fields=fields,
		filters={"name": ["in", names]},
		limit_page_length=len(names),
	)
	engine = SearchEngine(include_password=True)
	return {"results": engine._attach_values(rows)}
