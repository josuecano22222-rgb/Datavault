"""Permission-aware adapter for Frappe's legacy Data Export endpoint.

Frappe's Data Export uses ``frappe.get_list(fields=["*"])``, which already
removes unreadable Entry fields.  Datavault additionally needs to resolve the
remaining Entry Links to their specialized values.  This adapter keeps the
native filtering and response code, resolving only selected Entry value columns
in one batch per export.  Every other DocType is delegated to Frappe.
"""

from __future__ import annotations

import re
from typing import Any

import frappe
from frappe.core.doctype.data_export.exporter import DataExporter as NativeDataExporter
from frappe.model.utils import is_virtual_doctype

from datavault.datavault_config import PRIMARY_DOCTYPE, VALUE_FIELDS
from datavault.native_values import resolve_entry_rows

_REFLAGS = {
	"I": re.I,
	"L": re.L,
	"M": re.M,
	"U": re.U,
	"S": re.S,
	"X": re.X,
	"D": re.DEBUG,
}


class DatavaultLegacyExporter(NativeDataExporter):
	"""Native Data Export with permission-checked Entry value resolution."""

	def _selected_value_fields(self) -> list[str]:
		span = self.column_start_end.get((self.doctype, None))
		if not span:
			return []
		return [
			fieldname
			for fieldname in self.columns[span.start : span.end]
			if fieldname in VALUE_FIELDS
		]

	def add_data(self):
		# This is the v16 native method with one intentional insertion after the
		# permitted parent query: resolve selected Entry Links before any row is
		# formatted.  Keep the native owner, selection, ordering, and child logic.
		from frappe.query_builder import DocType

		if self.template and not self.with_data:
			return

		filters = self.filters
		if not frappe.permissions.can_export(self.parent_doctype):
			frappe.permissions.can_export(
				self.parent_doctype, raise_exception=True, is_owner=True
			)
			if isinstance(filters, dict):
				filters = {**filters, "owner": frappe.session.user}
			else:
				filters = [*(filters or []), ["owner", "=", frappe.session.user]]

		order_by = None
		table_columns = frappe.db.get_table_columns(self.parent_doctype)
		if "lft" in table_columns and "rgt" in table_columns:
			order_by = f"`tab{self.parent_doctype}`.`lft` asc"

		self.data = frappe.get_list(
			self.doctype,
			fields=["*"],
			filters=filters,
			limit_page_length=None,
			order_by=order_by,
		)
		value_fields = self._selected_value_fields()
		if value_fields:
			self.data = resolve_entry_rows(self.data, value_fields)
		# Native add_data_row uses attribute access for the synthetic quoted ID.
		self.data = [frappe._dict(row) for row in self.data]

		for doc in self.data:
			op = self.docs_to_export.get("op")
			names = self.docs_to_export.get("name")
			doc_name = doc.get("name")

			if names and op:
				if op == "=" and doc_name not in names:
					continue
				elif op == "!=" and doc_name in names:
					continue
			elif names:
				try:
					sflags = self.docs_to_export.get("flags", "I,U").upper()
					flags = 0
					for flag in re.split(r"\W+", sflags):
						flags |= _REFLAGS.get(flag, 0)
					if not re.compile(names, flags).match(doc_name or ""):
						continue
				except Exception:
					if doc_name not in names:
						continue

			rows = []
			self.add_data_row(rows, self.doctype, None, doc, 0)

			if self.all_doctypes:
				for child in self.child_doctypes:
					if is_virtual_doctype(child["doctype"]):
						continue
					child_table = DocType(child["doctype"])
					data_row = (
						frappe.qb.from_(child_table)
						.select("*")
						.where(child_table.parent == doc.name)
						.where(child_table.parentfield == child["parentfield"])
						.orderby(child_table.idx)
					)
					for child_index, child_doc in enumerate(data_row.run(as_dict=True)):
						self.add_data_row(
							rows, child["doctype"], child["parentfield"], child_doc, child_index
						)
			for row in rows:
				self.writer.writerow(row)


def _native_export_data():
	from frappe.core.doctype.data_export import exporter as native

	return native.export_data


@frappe.whitelist()
def export_data(
	doctype: str | list[str | dict[str, Any]] | None = None,
	parent_doctype: str | None = None,
	all_doctypes: bool | int | str = True,
	with_data: bool | int | str = False,
	select_columns: str | dict[str, list[str]] | None = None,
	file_type: str = "CSV",
	template: bool | str = False,
	filters: str | dict[str, Any] | list | None = None,
	export_without_column_meta: bool | str = False,
):
	"""Use the permission-aware exporter only for Datavault Entry."""

	first_doctype = doctype[0] if isinstance(doctype, list) else doctype
	if first_doctype != PRIMARY_DOCTYPE:
		return _native_export_data()(
			doctype=doctype,
			parent_doctype=parent_doctype,
			all_doctypes=all_doctypes,
			with_data=with_data,
			select_columns=select_columns,
			file_type=file_type,
			template=template,
			filters=filters,
			export_without_column_meta=export_without_column_meta,
		)

	from frappe.core.doctype.access_log.access_log import make_access_log

	make_access_log(
		doctype=first_doctype,
		file_type=file_type,
		columns=select_columns,
		filters=filters,
		method=parent_doctype,
	)
	template_bool = template.lower() == "true" if isinstance(template, str) else template
	export_without_meta_bool = (
		export_without_column_meta.lower() == "true"
		if isinstance(export_without_column_meta, str)
		else export_without_column_meta
	)
	exporter = DatavaultLegacyExporter(
		doctype=doctype,
		parent_doctype=parent_doctype,
		all_doctypes=all_doctypes,
		with_data=with_data,
		select_columns=select_columns,
		file_type=file_type,
		template=template_bool,
		filters=filters,
		export_without_column_meta=export_without_meta_bool,
	)
	return exporter.build_response()


__all__ = ["DatavaultLegacyExporter", "export_data"]
