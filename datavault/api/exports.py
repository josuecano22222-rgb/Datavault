"""Bounded, permission-aware exports for Datavault search results."""

from __future__ import annotations

import base64
import json
from typing import Any

import frappe

from datavault.api.search import _filters, _sort
from datavault.api.security import require_authentication, require_permission
from datavault.datavault_config import PRIMARY_DOCTYPE, VALUE_FIELDS
from datavault.export_utils import csv_content, xlsx_bytes
from datavault.native_values import permitted_entry_fields, readable_entry_value_fields
from datavault.search.engine import SearchEngine, execute_search
from datavault.translation import _

_EXPORT_COLUMNS = [
	("name", "ID"),
	("type", "Type"),
	("naming_series", "Naming Series"),
	("url_name", "URL"),
	("domain_name", "Domain"),
	("email_address", "Email"),
	("username", "Username"),
	("phone", "Phone"),
	("password", "Password"),
	("ipv4_or_ipv6", "IP"),
	("unknown", "Unknown"),
	("creation", "Created"),
	("modified", "Modified"),
]
_EXPORT_FIELDNAMES = {fieldname for fieldname, _ in _EXPORT_COLUMNS}
_EXPORT_LABELS = dict(_EXPORT_COLUMNS)
_MAX_EXPORT_ROWS = 10000
_EXPORT_PAGE_SIZE = 200


def _json_value(value: Any, label: str) -> Any:
	if value is None or value == "":
		return None
	if isinstance(value, str):
		text = value.strip()
		if not text or text == "null":
			return None
		# Frappe form clients often send a comma-separated string, while the
		# Vue client sends a JSON array. Parse only explicit JSON containers;
		# leave simple names and comma-separated values for the validators below.
		if not text.startswith(("[", "{")):
			return value
		try:
			value = json.loads(text)
		except (TypeError, ValueError):
			frappe.throw(_("{0} must be JSON").format(label), frappe.ValidationError)
	return value


def _selected_columns(value: Any) -> list[str]:
	value = _json_value(value, "Columns")
	if value is None:
		return [fieldname for fieldname, _ in _EXPORT_COLUMNS]
	if isinstance(value, str):
		value = [part.strip() for part in value.split(",") if part.strip()]
	if not isinstance(value, (list, tuple)) or not value or len(value) > len(_EXPORT_COLUMNS):
		frappe.throw(_("Select a valid export column list"), frappe.ValidationError)
	columns = []
	for fieldname in value:
		if not isinstance(fieldname, str) or fieldname not in _EXPORT_FIELDNAMES:
			frappe.throw(_("The export contains an unsupported column"), frappe.ValidationError)
		if fieldname not in columns:
			columns.append(fieldname)
	return columns


def _selected_names(value: Any) -> list[str] | None:
	value = _json_value(value, "Entry selection")
	if value is None:
		return None
	if isinstance(value, str):
		value = [part.strip() for part in value.split(",") if part.strip()]
	if not isinstance(value, (list, tuple)) or not value or len(value) > _MAX_EXPORT_ROWS:
		frappe.throw(_("Select between 1 and 10000 entries"), frappe.ValidationError)
	if any(not isinstance(name, (str, int)) or not str(name).strip() for name in value):
		frappe.throw(_("Invalid entry selection"), frappe.ValidationError)
	return list(dict.fromkeys(str(name).strip() for name in value))


def _selected_rows(names: list[str]) -> list[dict]:
	# Do not request Entry Link columns that the current user cannot read.  The
	# attachment step will return those values as omitted/unauthorized instead.
	fields = [
		*permitted_entry_fields(("name", "type", "naming_series", "creation", "modified")),
		*readable_entry_value_fields(),
	]
	rows = []
	for start in range(0, len(names), 200):
		chunk = names[start : start + 200]
		rows.extend(
			frappe.get_list(
				PRIMARY_DOCTYPE,
				fields=fields,
				filters={"name": ["in", chunk]},
				limit_page_length=len(chunk),
			)
		)
	# get_list applies DocType and user permissions. Attach specialized values
	# through the same permission-aware loader used by search.
	rows = SearchEngine(include_password=True)._attach_values(rows)
	by_name = {row.get("name"): row for row in rows}
	return [by_name[name] for name in names if name in by_name]


def _filtered_rows(
	*,
	query: str,
	mode: str,
	scope: Any,
	scopes: Any,
	types: Any,
	filters: Any,
	sort: Any,
	exclude_query: str,
	filter_groups: Any,
	max_rows: int,
) -> tuple[list[dict], int]:
	collected = []
	page = 1
	total = None
	# The page size must stay constant: the offset is derived from it, so shrinking
	# the last page would re-read earlier rows and skip the remaining ones.
	page_size = min(_EXPORT_PAGE_SIZE, max_rows)
	while len(collected) < max_rows:
		result = execute_search(
			query or "",
			mode=mode,
			scopes=scopes if scopes is not None else scope,
			types=types,
			filters=_filters(filters),
			include_password=True,
			sort=_sort(sort),
			page=page,
			page_size=page_size,
			exclude_query=exclude_query or "",
			filter_groups=filter_groups,
			# Count once; the remaining pages reuse the first page's total.
			known_total=total,
		)
		total = result["total"]
		rows = result["results"]
		if not rows:
			break
		collected.extend(rows)
		if len(rows) < page_size:
			break
		page += 1
	return collected[:max_rows], total or 0


def _log_export(file_format: str, columns: list[str], *, rows: int, selected: bool) -> None:
	"""Record who exported what, as Frappe's native exporters do.

	The search text and filters are deliberately left out because either can
	contain a stored value.
	"""

	from frappe.core.doctype.access_log.access_log import make_access_log

	make_access_log(
		doctype=PRIMARY_DOCTYPE,
		file_type=file_format.upper(),
		method="datavault.api.exports.export_search_results",
		filters={"scope": "selected" if selected else "filtered", "rows": rows},
		columns=", ".join(columns),
	)


def _csv_content(rows: list[dict], columns: list[str]) -> str:
	return csv_content(rows, columns, _EXPORT_LABELS)


def _json_content(rows: list[dict], columns: list[str]) -> str:
	return json.dumps(
		[{fieldname: row.get(fieldname) for fieldname in columns} for row in rows],
		ensure_ascii=False,
		default=str,
	)


def _xlsx_content(rows: list[dict], columns: list[str]) -> str:
	try:
		content = xlsx_bytes(rows, columns, _EXPORT_LABELS)
	except ImportError:
		frappe.throw(_("XLSX export requires openpyxl"), frappe.ValidationError)
	return base64.b64encode(content).decode("ascii")


@frappe.whitelist(methods=["POST"])
def export_search_results(
	query: str = "",
	mode: str = "partial",
	scope: Any = "all",
	scopes: Any = None,
	types: Any = None,
	filters: Any = None,
	include_password: bool = True,
	sort: Any = None,
	exclude_query: str = "",
	max_rows: int = 10000,
	filter_groups: Any = None,
	entry_names: Any = None,
	columns: Any = None,
	file_format: str = "csv",
):
	"""Export filtered or selected records as CSV, XLSX, or JSON.

	The default remains a CSV containing the original plaintext values. XLSX
	content is base64 encoded for safe transport through Frappe's JSON API.
	"""

	require_authentication()
	require_permission(PRIMARY_DOCTYPE, "read")
	try:
		max_rows = int(max_rows)
	except (TypeError, ValueError):
		frappe.throw(_("Invalid export size"), frappe.ValidationError)
	if max_rows < 1 or max_rows > _MAX_EXPORT_ROWS:
		frappe.throw(_("Export size must be between 1 and 10000"), frappe.ValidationError)

	columns = _selected_columns(columns)
	names = _selected_names(entry_names)
	file_format = str(file_format or "csv").strip().lower()
	file_format = {"excel": "xlsx"}.get(file_format, file_format)
	if file_format not in {"csv", "xlsx", "json"}:
		frappe.throw(_("Export format must be CSV, XLSX, or JSON"), frappe.ValidationError)

	requested = len(names) if names is not None else None
	if names is not None:
		all_rows = _selected_rows(names)
		total = len(all_rows)
		rows = all_rows[:max_rows]
		truncated = len(all_rows) > len(rows)
	else:
		rows, total = _filtered_rows(
			query=query,
			mode=mode,
			scope=scope,
			scopes=scopes,
			types=types,
			filters=filters,
			sort=sort,
			exclude_query=exclude_query,
			filter_groups=filter_groups,
			max_rows=max_rows,
		)
		truncated = len(rows) < total

	if file_format == "json":
		content = _json_content(rows, columns)
		content_type = "application/json; charset=utf-8"
		encoding = None
	elif file_format == "xlsx":
		content = _xlsx_content(rows, columns)
		content_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
		encoding = "base64"
	else:
		content = _csv_content(rows, columns)
		content_type = "text/csv; charset=utf-8"
		encoding = None
	_log_export(file_format, columns, rows=len(rows), selected=names is not None)
	extension = {"csv": "csv", "xlsx": "xlsx", "json": "json"}[file_format]
	return {
		"filename": f"datavault-search.{extension}",
		"content_type": content_type,
		"content": content,
		"encoding": encoding,
		"format": file_format,
		"columns": columns,
		"rows": len(rows),
		"total": total,
		"requested": requested,
		"truncated": truncated,
		"password_included": True,
	}
