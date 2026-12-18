"""Permission-checked values used by Datavault's native print format."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import frappe

from datavault.datavault_config import (
	PRIMARY_DOCTYPE,
	VALUE_FIELDS,
	DatavaultValidationError,
	get_field_label,
	get_visible_fields,
)
from datavault.native_values import can_read_entry_value

_PRINT_FORMAT_NAME = "Datavault Entry Values"
_PRINT_TEMPLATE_PATH = (
	Path(__file__).parent
	/ "datavault"
	/ "print_format"
	/ "datavault_entry_values"
	/ "datavault_entry_values.html"
)


def get_print_format_template(jenv, print_format):
	"""Return the shipped template only for Datavault's own Print Format.

	Frappe v16 calls this hook before its custom-format/module-file fallback.
	Returning ``None`` for other formats preserves the normal hook chain and all
	native Print Format behavior.
	"""

	if (
		getattr(print_format, "doc_type", None) != PRIMARY_DOCTYPE
		or getattr(print_format, "name", None) != _PRINT_FORMAT_NAME
	):
		return None
	return jenv.from_string(_PRINT_TEMPLATE_PATH.read_text())


def get_entry_print_context(doc: Any) -> dict[str, Any]:
	"""Return printable rows without bypassing specialized DocType permissions.

	Frappe calls ``DatavaultEntry.before_print`` only after its normal print
	permission validation.  Each linked value is then fetched through
	``frappe.get_list`` so role, user, share, and field permissions still apply.
	Unavailable values are omitted and flagged rather than replaced with an
	opaque Link name or fetched with ``ignore_permissions``.
	"""

	try:
		fieldnames = get_visible_fields(doc.get("type"))
	except DatavaultValidationError:
		# Invalid legacy records should still be printable as metadata, without
		# inventing a combination type or exposing irrelevant values.
		fieldnames = ()

	values: dict[str, Any] = {fieldname: None for fieldname in VALUE_FIELDS}
	unauthorized = False
	for fieldname in fieldnames:
		link = doc.get(fieldname)
		if not link:
			values[fieldname] = None
			continue
		if not can_read_entry_value(fieldname):
			values[fieldname] = None
			unauthorized = True
			continue
		doctype, value_field, _, _ = VALUE_FIELDS[fieldname]
		try:
			rows = frappe.get_list(
				doctype,
				fields=["name", value_field],
				filters={"name": link},
				limit_page_length=1,
			)
		except frappe.PermissionError:
			rows = []
		if not rows or rows[0].get(value_field) is None:
			values[fieldname] = None
			unauthorized = True
			continue
		# Do not normalize this value.  In particular, password leading and
		# trailing whitespace is part of the plaintext value being printed.
		values[fieldname] = rows[0].get(value_field)

	rows = [
		{
			"fieldname": fieldname,
			"label": get_field_label(fieldname),
			"value": values[fieldname],
		}
		for fieldname in fieldnames
		if values.get(fieldname) is not None
	]
	return {"rows": rows, "values": values, "unauthorized": unauthorized}
