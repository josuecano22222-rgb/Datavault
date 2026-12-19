"""Authentication, authorization, and secret-safe helpers for Datavault APIs."""

from __future__ import annotations

from typing import Any

import frappe

from datavault.translation import _


def is_true(value: Any) -> bool:
	if isinstance(value, str):
		return value.strip().lower() in {"1", "true", "yes", "on"}
	return bool(value)


def require_authentication() -> str:
	user = getattr(frappe.session, "user", None)
	if not user or user == "Guest":
		frappe.throw(_("Authentication is required"), frappe.PermissionError)
	return user


def has_permission(doctype: str, ptype: str = "read", doc: Any = None) -> bool:
	require_authentication()
	return bool(frappe.has_permission(doctype, ptype=ptype, doc=doc))


def require_permission(doctype: str, ptype: str = "read", doc: Any = None) -> None:
	if not has_permission(doctype, ptype, doc):
		frappe.throw(
			_("You do not have permission to {0} {1}").format(ptype, doctype), frappe.PermissionError
		)


def quote_identifier(identifier: str) -> str:
	"""Quote a whitelisted SQL identifier for the active Frappe database."""

	if not identifier or any(char in identifier for char in '\x00`"'):
		raise ValueError("Invalid SQL identifier")
	db_type = getattr(frappe.db, "db_type", None) or getattr(frappe.conf, "db_type", None) or "mariadb"
	quote = '"' if db_type == "postgres" else "`"
	return f"{quote}{identifier}{quote}"


def table_name(doctype: str) -> str:
	return quote_identifier(f"tab{doctype}")


def column_name(fieldname: str) -> str:
	return quote_identifier(fieldname)


def qualified_column(doctype: str, fieldname: str) -> str:
	return f"{table_name(doctype)}.{column_name(fieldname)}"


def permission_query_conditions(doctype: str) -> str:
	"""Return Frappe's record/user/share permission SQL for a DocType.

	Frappe 16's public helper initializes the active query engine and owns the
	hook, user-permission, owner, and sharing logic.  It builds conditions only; it
	does not execute the search.  All search values remain bound parameters.  If
	the helper is unavailable, the search fails closed rather than dropping record
	permissions.
	"""

	require_authentication()
	try:
		condition = frappe.build_match_conditions(doctype, as_condition=True)
		return condition or ""
	except Exception:
		# Do not log the traceback: it can contain document names or values.
		frappe.logger("datavault.security").warning("Datavault permission conditions are unavailable")
		raise RuntimeError("Permission conditions are unavailable") from None


def validate_pagination(page: int = 1, page_size: int = 25) -> tuple[int, int, int]:
	try:
		page = int(page)
		page_size = int(page_size)
	except (TypeError, ValueError):
		frappe.throw(_("Page and page size must be integers"), frappe.ValidationError)
	if page < 1:
		frappe.throw(_("Page must be at least 1"), frappe.ValidationError)
	if page_size < 1 or page_size > 200:
		frappe.throw(_("Page size must be between 1 and 200"), frappe.ValidationError)
	return page, page_size, (page - 1) * page_size


def validate_sort(sort: list[dict[str, str]] | None) -> list[tuple[str, str]]:
	"""Validate client sorting against the primary DocType's safe columns."""

	allowed = {
		"name": "name",
		"type": "type",
		"naming_series": "naming_series",
		"creation": "creation",
		"modified": "modified",
	}
	if not sort:
		return [("modified", "desc"), ("name", "asc")]
	if not isinstance(sort, list) or len(sort) > 3:
		frappe.throw(_("Invalid sort specification"), frappe.ValidationError)
	result: list[tuple[str, str]] = []
	for item in sort:
		if not isinstance(item, dict) or item.get("field") not in allowed:
			frappe.throw(_("Invalid sort field"), frappe.ValidationError)
		direction = str(item.get("direction", "asc")).lower()
		if direction not in {"asc", "desc"}:
			frappe.throw(_("Invalid sort direction"), frappe.ValidationError)
		result.append((allowed[item["field"]], direction))
	if not any(field == "name" for field, _ in result):
		result.append(("name", "asc"))
	return result
