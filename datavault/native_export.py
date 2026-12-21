"""Native Frappe export integration for Datavault Entry.

Frappe's Data Import exporter normally writes the stored Link value.  Datavault
Entry stores an opaque Link to one of eight specialized value DocTypes, so a
plain native export would contain identifiers rather than the original values.
This module keeps Frappe's native exporter, filters, permissions, and response
builders, then resolves selected Links through permission-aware value lookups.

The whitelisted override is deliberately narrow: every other DocType is handled
by Frappe's original function.
"""

from __future__ import annotations

from typing import Any

import frappe
from frappe.core.doctype.data_import.exporter import Exporter, get_export_filters
from frappe.model.utils.user_settings import get_user_settings

from datavault.datavault_config import PRIMARY_DOCTYPE, VALUE_FIELDS
from datavault.export_utils import LITERAL_SHEET_NAME, protect_csv_marker
from datavault.native_values import permitted_export_fields, resolve_entry_rows
from datavault.translation import _


def linked_value_projection(fieldname: str, *, alias: bool = True) -> str:
	"""Return Frappe v16 link-field projection syntax for a Datavault value."""

	if fieldname not in VALUE_FIELDS:
		raise ValueError("Not a Datavault value field")
	value_field = VALUE_FIELDS[fieldname][1]
	projection = f"{fieldname}.{value_field}"
	if alias:
		# The alias keeps the parent DocField's key in the resulting dictionary,
		# so Exporter.add_data_row continues to read the original fieldname.
		projection += f" as {fieldname}"
	return projection


def _format_column_name(df: Any) -> str:
	return f"`tab{df.parent}`.`{df.fieldname}`"


class DatavaultEntryExporter(Exporter):
	"""Frappe Exporter with permission-aware authoritative-value projections."""

	def get_all_exportable_fields(self):
		self.export_fields = permitted_export_fields(self.export_fields)
		return super().get_all_exportable_fields()

	def get_exportable_fields(self, doctype: str, fieldnames: list[str]):
		"""Keep the provider's virtual Entry ID in native export templates."""

		fields = super().get_exportable_fields(doctype, fieldnames)
		if doctype != self.doctype or "entry_name" not in fieldnames:
			return fields

		by_fieldname = {}
		for df in fields:
			# The native exporter prepends its synthetic ID field.  Keep that
			# field if metadata also happens to expose a field named ``name``.
			by_fieldname.setdefault(df.fieldname, df)
		ordered = []
		seen = set()
		for fieldname in fieldnames:
			if fieldname == "entry_name":
				df = frappe._dict(
					{
						"fieldtype": "Data",
						"fieldname": "entry_name",
						"label": "Entry ID",
						"parent": self.doctype,
						"reqd": 0,
					}
				)
			else:
				df = by_fieldname.get(fieldname)
			if df is None or df.fieldname in seen:
				continue
			ordered.append(df)
			seen.add(df.fieldname)
		# Preserve any framework-added field not explicitly represented above.
		for df in fields:
			if df.fieldname not in seen:
				ordered.append(df)
				seen.add(df.fieldname)
		return ordered

	def _parent_field(self, df: Any) -> str:
		if df.parent == self.doctype and df.fieldname == "entry_name":
			return f"`tab{self.doctype}`.`name` as entry_name"
		# Keep the Entry Link ID in the SQL result.  The shared resolver replaces
		# it with the raw value only after frappe.get_list has applied target
		# record permissions.  A SQL join alone is not an authorization check.
		return _format_column_name(df)

	def get_csv_array_for_export(self):
		rows = super().get_csv_array_for_export()
		if self.file_type != "CSV":
			return rows
		return [[protect_csv_marker(value) for value in row] for row in rows]

	def build_response(self):
		"""Write Excel cells literally; every other format stays native.

		Frappe's builder converts HTML-looking text to Markdown, which would alter a
		value such as ``a<b>c`` in a file that is meant to be edited and re-imported.
		"""

		if self.file_type != "Excel":
			return super().build_response()

		from frappe.desk.utils import provide_binary_file
		from frappe.utils.xlsxutils import get_default_xlsx_styles, make_xlsx

		data = self.get_csv_array_for_export()
		styles = get_default_xlsx_styles(columns=self.fields, data=data[1:], currency_formatting=False)
		content = make_xlsx(data, LITERAL_SHEET_NAME, styles=styles).getvalue()
		provide_binary_file(frappe._(self.doctype), "xlsx", content)

	def get_data_as_docs(self):
		"""Use Frappe's native parent/child/provider export flow.

		This mirrors v16's ``Exporter.get_data_as_docs``.  The SQL query selects
		Entry Link IDs; :func:`resolve_entry_rows` then performs batched,
		permission-aware target lookups before native row construction.  Keeping
		the rest of this method identical preserves owner-only exports, child
		tables, provider rows, ordering, and page limits.
		"""

		filters = get_export_filters(self.doctype, self.export_filters)
		if self.meta.is_nested_set():
			order_by = "lft ASC"
		elif self.order_by:
			order_by = self.order_by
		else:
			order_by = "creation DESC"

		parent_fields = [self._parent_field(df) for df in self.fields if df.parent == self.doctype]
		parent_data = frappe.db.get_list(
			self.doctype,
			filters=filters,
			fields=["name", "owner", *parent_fields],
			limit_page_length=self.export_page_length,
			order_by=order_by,
			as_list=0,
		)
		value_fields = [
			df.fieldname for df in self.fields if df.parent == self.doctype and df.fieldname in VALUE_FIELDS
		]
		parent_data = resolve_entry_rows(parent_data, value_fields)
		parent_names = [parent["name"] for parent in parent_data]

		child_data = {}
		for key in self.exportable_fields:
			if key == self.doctype or key in self.provider_tables:
				continue
			child_table_df = self.meta.get_field(key)
			child_table_doctype = child_table_df.options
			child_fields = [
				"name",
				"idx",
				"parent",
				"parentfield",
				*list({_format_column_name(df) for df in self.fields if df.parent == child_table_doctype}),
			]
			child_data[key] = frappe.get_list(
				child_table_doctype,
				parent_doctype=self.doctype,
				filters={
					"parent": ("in", parent_names),
					"parentfield": child_table_df.fieldname,
					"parenttype": self.doctype,
				},
				fields=child_fields,
				order_by="idx asc",
				as_list=0,
			)

		grouped_children_data = self.group_children_data_by_parent(child_data)
		provider_rows = self.get_provider_rows(parent_names)
		for doc in parent_data:
			related_children_docs = grouped_children_data.get(str(doc["name"]), {})
			yield {**doc, **related_children_docs, **provider_rows.get(doc["name"], {})}


def _native_download_template():
	# Import the original function directly.  Frappe applies override hooks in
	# its HTTP handler; calling this module's function directly avoids recursion.
	from frappe.core.doctype.data_import import data_import as native

	return native.download_template


@frappe.whitelist()
def download_template(
	doctype: str,
	export_fields: str | dict[str, list[str]] | None = None,
	export_records: str | None = None,
	export_filters: str | dict[str, Any] | list[list[Any]] | None = None,
	file_type: str = "CSV",
):
	"""Export through Frappe, resolving Datavault Links to their raw values."""

	if doctype != PRIMARY_DOCTYPE:
		return _native_download_template()(
			doctype=doctype,
			export_fields=export_fields,
			export_records=export_records,
			export_filters=export_filters,
			file_type=file_type,
		)

	frappe.has_permission(doctype, "read", throw=True)
	export_fields = frappe.parse_json(export_fields)
	export_filters = frappe.parse_json(export_filters)
	if not isinstance(export_fields, dict):
		frappe.throw(_("Select fields to export"), frappe.ValidationError)
	export_data = export_records != "blank_template"

	list_settings = frappe.parse_json(get_user_settings(doctype)).get("List", {})
	sort_by = list_settings.get("sort_by")
	sort_order = list_settings.get("sort_order")
	if sort_by and not frappe.get_meta(doctype).get_field(sort_by):
		sort_by = None
	if sort_order and sort_order.upper() not in ("ASC", "DESC"):
		sort_order = None
	order_by = f"{sort_by} {sort_order}" if sort_by and sort_order else None

	exporter = DatavaultEntryExporter(
		doctype,
		export_fields=export_fields,
		export_data=export_data,
		export_filters=export_filters,
		file_type=file_type,
		export_page_length=5 if export_records == "5_records" else None,
		order_by=order_by,
	)
	exporter.build_response()
