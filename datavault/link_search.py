"""Link field suggestions that show stored text as text.

Frappe's Link control escapes a suggestion's description and then undoes that escape, so
HTML in it becomes part of the page. Datavault values, passwords in particular, may
contain any text. Escaping it here once more makes the control display it literally,
wherever such a Link field is used: forms, list filters, and other apps' DocTypes.
"""

from __future__ import annotations

from html import escape
from typing import Any

import frappe
from frappe.desk.search import search_link as native_search_link

from datavault.datavault_config import VALUE_FIELDS

_VALUE_DOCTYPES = frozenset(config[0] for config in VALUE_FIELDS.values())


@frappe.whitelist()
def search_link(
	doctype: str,
	txt: str,
	query: str | None = None,
	filters: str | dict | list | None = None,
	page_length: int = 10,
	searchfield: str | None = None,
	reference_doctype: str | None = None,
	ignore_user_permissions: bool = False,
	**options: Any,
) -> list[dict]:
	"""Delegate to Frappe, then escape the descriptions of Datavault values."""

	# Frappe's handler passes request metadata to functions that accept any keyword.
	options.pop("cmd", None)
	# The callee is fixed. ``frappe.call`` only drops options this Frappe version lacks.
	rows = frappe.call(  # nosemgrep
		native_search_link,
		doctype=doctype,
		txt=txt,
		query=query,
		filters=filters,
		page_length=page_length,
		searchfield=searchfield,
		reference_doctype=reference_doctype,
		ignore_user_permissions=ignore_user_permissions,
		**options,
	)
	if doctype in _VALUE_DOCTYPES:
		for row in rows:
			if row.get("description"):
				row["description"] = escape(row["description"], quote=False)
	return rows
