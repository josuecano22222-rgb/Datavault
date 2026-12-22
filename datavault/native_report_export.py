"""Native report-view export adapter for Datavault Entry (Frappe v16).

Frappe's report exporter can project a Link's target field, but its label and
duration helpers do not understand Datavault's Entry Link notation consistently.
This adapter validates the original request with Frappe, then uses an aligned
query-field list and label-field list for both immediate and background exports.
Other DocTypes are delegated to Frappe's original whitelisted function.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

import frappe

from datavault.datavault_config import PRIMARY_DOCTYPE, VALUE_FIELDS
from datavault.export_utils import LITERAL_SHEET_NAME, protect_csv_marker
from datavault.native_values import can_read_entry_value, resolve_link_values

_ALIAS_SPLIT = re.compile(r"\s+as\s+", re.IGNORECASE)
_PRIMARY_QUALIFIED_FIELD = re.compile(r"^`?tab" + re.escape(PRIMARY_DOCTYPE) + r"`?\.`?([A-Za-z_]\w*)`?$")


def _field_key(field: Any) -> str | None:
	if not isinstance(field, str):
		return None
	return _ALIAS_SPLIT.split(field.strip(), maxsplit=1)[0].strip()


def value_field_name(field: Any) -> str | None:
	"""Return the Entry field represented by a simple or qualified field.

	Accepted forms are ``url_name``, ``url_name.url_name``, and the equivalent
	backtick-qualified Entry field.  Alias suffixes are ignored for identification;
	the adapter emits a canonical fieldname for labels and a safe projection for
	the query (without requiring an alias for list-valued report rows).
	"""

	key = _field_key(field)
	if not key:
		return None
	unquoted_key = key.strip("`")
	if unquoted_key in VALUE_FIELDS:
		return unquoted_key

	match = _PRIMARY_QUALIFIED_FIELD.fullmatch(key)
	if match and match.group(1) in VALUE_FIELDS:
		return match.group(1)

	# Frappe's query engine also accepts link_field.target_field.  Accept that
	# notation at the adapter boundary, but normalize it before Frappe's report
	# validator and label parser see it.
	parts = [part.strip().strip("`") for part in key.split(".")]
	if len(parts) == 2:
		parent_field, target_field = parts
		if parent_field in VALUE_FIELDS and target_field == VALUE_FIELDS[parent_field][1]:
			return parent_field
	return None


def _field_for_validation(field: Any) -> Any:
	"""Normalize only Datavault value fields for Frappe's report validator."""

	fieldname = value_field_name(field)
	return fieldname if fieldname is not None else field


def _references_specialized_value(field: Any) -> bool:
	"""Identify projections that can bypass the two-sided value permission check.

	Frappe accepts more than the canonical ``entry_field.value_field`` form. A
	link-qualified ``name``/``owner`` field, a wildcard, an aggregate dictionary,
	or a direct specialized-table reference can otherwise reach the native query
	without record-level target authorization. Keep unrelated report fields
	untouched, but fail closed for every recognizable Datavault value reference.
	"""

	if isinstance(field, Mapping):
		return any(
			_references_specialized_value(key) or _references_specialized_value(value)
			for key, value in field.items()
		)
	if not isinstance(field, str):
		return False

	# Remove quoting so both Frappe's dotted notation and SQL-qualified fields
	# can be inspected without executing or parsing the expression ourselves.
	text = _field_key(field) or ""
	text = text.replace("`", "").replace('"', "")
	if not text:
		return False
	if text in VALUE_FIELDS:
		return True
	lower = text.casefold()

	for fieldname, (doctype, value_field, _, _) in VALUE_FIELDS.items():
		if doctype.casefold() in lower:
			return True
		# A dotted reference makes the fieldname a Link/target projection;
		# aggregate functions make a bare Entry Link field a query expression.
		if re.search(rf"(?<![A-Za-z0-9_]){re.escape(fieldname)}(?![A-Za-z0-9_])", text):
			if "." in text or re.search(r"\b(?:count|sum|avg)\s*\(", text, re.IGNORECASE):
				return True
		if PRIMARY_DOCTYPE.casefold() in lower and value_field.casefold() in lower:
			return True
	return False


def _field_list(fields: Any) -> list:
	if isinstance(fields, str):
		fields = frappe.parse_json(fields) or [fields]
	if not isinstance(fields, (list, tuple)):
		fields = [fields] if fields else []
	if not fields:
		fields = ["name"]
	return list(fields)


def prepare_report_fields(fields: Any) -> tuple[list, list]:
	"""Return aligned ``(query_fields, label_fields)`` lists.

	Unauthorized Entry or target-value columns are omitted from both lists.  Other
	fields, including aggregates and child-table expressions, remain subject to
	Frappe's native validation and query permission handling.
	"""

	fields = _field_list(fields)
	query_fields = []
	label_fields = []
	for field in fields:
		fieldname = value_field_name(field)
		if fieldname is None:
			if not _references_specialized_value(field):
				query_fields.append(field)
				label_fields.append(field)
			continue
		if not can_read_entry_value(fieldname):
			continue
		# Select the Entry Link ID, not the target table value.  The value is
		# resolved after the query through frappe.get_list so record-level
		# permissions are enforced and unauthorized values become empty cells.
		# The canonical fieldname also gives Frappe's label parser the correct
		# DocField and keeps query/label positions aligned.
		query_fields.append(fieldname)
		label_fields.append(fieldname)
	return query_fields, label_fields


def _validated_form_params():
	"""Validate a copied request after normalizing Datavault field notation."""

	from frappe.desk import reportview as native_reportview

	data = frappe._dict(frappe.local.form_dict)
	native_reportview.clean_params(data)
	# parse_json is needed before normalizing fields because report requests
	# commonly send a JSON-encoded list rather than an actual list.
	native_reportview.parse_json(data)
	if isinstance(data.get("fields"), (list, tuple)):
		data["fields"] = [_field_for_validation(field) for field in data["fields"]]
	elif data.get("fields"):
		data["fields"] = [_field_for_validation(data["fields"])]
	# validate_args performs the native wildcard, group-by, filter, and
	# permlevel checks.  It also parses JSON again, which is harmless after the
	# first pass because the values are now native Python objects.
	native_reportview.validate_args(data)
	return data


def _prepare_form_params(form_params: Any) -> Any:
	prepared = frappe._dict(form_params)
	query_fields, label_fields = prepare_report_fields(prepared.get("fields"))
	prepared["fields"] = query_fields
	# This private key is consumed by _export_query and is never passed to the
	# database query.  It survives background-job serialization.
	prepared["_datavault_label_fields"] = label_fields
	return prepared


def _append_owner_field(fields: Any, owner_field: str) -> list:
	if isinstance(fields, (list, tuple)):
		return [*fields, owner_field]
	if fields in (None, "", []):
		return [owner_field]
	# Keep scalar/dict field expressions instead of silently dropping them when
	# the owner column is needed for owner-only export permission checks.
	return [fields, owner_field]


def _resolve_report_values(rows: Any, columns: list[tuple[int, str]]) -> Any:
	"""Resolve selected Entry Link columns after the native query has run.

	``columns`` contains ``(row_index, entry_fieldname)`` pairs.  Report exports
	use list rows, but dictionary rows are supported as well for callers that use
	the adapter internally.  Each specialized field is fetched in bounded batches;
	an inaccessible Link becomes ``None`` rather than leaking its target value.
	"""

	if not columns or not rows:
		return rows
	rows = [list(row) if not isinstance(row, (Mapping, list)) else row for row in rows]

	def get_value(row: Any, index: int, fieldname: str) -> Any:
		if isinstance(row, Mapping):
			return row.get(fieldname)
		return row[index] if index < len(row) else None

	def set_value(row: Any, index: int, fieldname: str, value: Any) -> None:
		if isinstance(row, Mapping):
			row[fieldname] = value
		else:
			row[index] = value

	for index, fieldname in columns:
		if not can_read_entry_value(fieldname):
			for row in rows:
				set_value(row, index, fieldname, None)
			continue
		names = [get_value(row, index, fieldname) for row in rows]
		values = resolve_link_values(fieldname, (name for name in names if name))
		for row in rows:
			link = get_value(row, index, fieldname)
			set_value(row, index, fieldname, values.get(str(link)) if link and str(link) in values else None)
	return rows


def _export_query(form_params: Any, csv_params: Any, populate_response: bool = True):
	"""Frappe v16 report export with aligned Datavault labels and values."""

	from frappe.core.doctype.access_log.access_log import make_access_log
	from frappe.desk.reportview import (
		_reorder_by_visible_names,
		_restrict_to_names,
		append_totals_row,
		clean_params,
		get_field_info,
		handle_duration_fieldtype_values,
	)
	from frappe.desk.utils import get_csv_bytes, provide_binary_file
	from frappe.model.qb_query import DatabaseQuery
	from frappe.utils.xlsxutils import get_default_xlsx_styles, handle_html, make_xlsx

	# Background jobs deserialize keyword arguments as plain dictionaries.  The
	# native exporter uses attribute access for report_name/filters, so restore
	# Frappe's dict type at this boundary as well as during the immediate call.
	form_params = frappe._dict(form_params)
	# Background jobs deserialize plain dictionaries.  Reapply Frappe's HTTP
	# parameter boundary here as well as during the initial request, and never
	# accept either query permission bypass flag from serialized input.
	clean_params(form_params)
	form_params.pop("ignore_user_permissions", None)
	# Recompute the projection at the execution boundary.  This makes immediate
	# and background exports identical and prevents a serialized private label
	# list from becoming a second, potentially misaligned source of truth.
	form_params.pop("_datavault_label_fields", None)
	query_fields, label_fields = prepare_report_fields(form_params.get("fields"))
	form_params["fields"] = query_fields
	value_columns = []
	for index, fieldname in enumerate(label_fields):
		value_fieldname = value_field_name(fieldname)
		if value_fieldname:
			value_columns.append((index, value_fieldname))

	doctype = form_params.pop("doctype")
	owner_field = f"`tab{doctype}`.`owner`"
	form_params["fields"] = _append_owner_field(form_params["fields"], owner_field)
	label_fields = _append_owner_field(label_fields, owner_field)
	file_format_type = form_params.pop("file_format_type")
	title = form_params.pop("title", doctype)
	add_totals_row = 1 if form_params.pop("add_totals_row", None) == "1" else None
	translate_values = 1 if form_params.pop("translate_values", None) == "1" else None

	visible_names = form_params.pop("visible_names", None)
	if isinstance(visible_names, str):
		visible_names = frappe.parse_json(visible_names)
	if not (isinstance(visible_names, list) and visible_names):
		visible_names = None

	if selection := form_params.pop("selected_items", None):
		_restrict_to_names(form_params, doctype, frappe.parse_json(selection))

	if visible_names:
		_restrict_to_names(form_params, doctype, visible_names)
		form_params["order_by"] = None
		form_params.pop("page_length", None)
		form_params.pop("limit_page_length", None)
		form_params.pop("start", None)

	make_access_log(
		doctype=doctype,
		file_type=file_format_type,
		report_name=form_params.report_name,
		filters=form_params.filters,
	)

	db_query = DatabaseQuery(doctype)
	ret = db_query.execute(**form_params)
	ret = _resolve_report_values(ret, value_columns)

	if visible_names:
		ret = _reorder_by_visible_names(ret, form_params.get("fields", []), doctype, visible_names)

	if not frappe.permissions.can_export(doctype):
		if frappe.permissions.can_export(doctype, is_owner=True):
			for row in ret:
				if row[-1] != frappe.session.user:
					raise frappe.PermissionError(
						frappe._("You are not allowed to export {} doctype").format(doctype)
					)
		else:
			raise frappe.PermissionError(frappe._("You are not allowed to export {} doctype").format(doctype))

	if add_totals_row:
		ret = append_totals_row(ret)

	query_fields = list(db_query.fields)
	if len(query_fields) != len(label_fields):
		# Never emit a header/value mismatch.  This should only be reachable if
		# a future Frappe query engine changes its field contract.
		frappe.throw(
			frappe._("The export fields could not be validated"),
			frappe.ValidationError,
		)

	# Do not pass Datavault link projections to Frappe's label parser: its
	# simple dot-notation parser predates Datavault's Entry Link mapping.  Use
	# the canonical Entry field for those columns and native query fields for
	# every other column.  Each call returns exactly one metadata dictionary.
	fields_info = []
	for query_field, label_field in zip(query_fields, label_fields, strict=True):
		fieldname = value_field_name(label_field)
		metadata_field = label_field if fieldname else query_field
		info = get_field_info([metadata_field], doctype)[0]
		if fieldname:
			# These columns contain data, never translated Link labels/titles.
			info.update({"fieldtype": "Data", "translatable": False, "options": None})
		fields_info.append(info)

	labels = [info["label"] for info in fields_info]
	sr_label = frappe._("Sr")
	data = [[sr_label, *labels]]
	if frappe.local.lang == "en" or not translate_values:
		data.extend([index + 1, *list(row)] for index, row in enumerate(ret))
	elif translate_values:
		translatable_fields = [field["translatable"] for field in fields_info]
		processed_data = []
		for index, row in enumerate(ret):
			processed_row = [index + 1] + [
				frappe._(value) if translatable_fields[column] else value for column, value in enumerate(row)
			]
			processed_data.append(processed_row)
		data.extend(processed_data)

	# Use the aligned label fields here.  In particular, a simple Entry Link
	# field is metadata-only for duration formatting (it is not a Duration), while
	# an ordinary Duration field retains its native query notation and hide_days.
	data = handle_duration_fieldtype_values(doctype, data, label_fields)

	# Frappe converts HTML-looking text to Markdown on export.  Datavault values are
	# literal text, so ``a<b>c`` must not be rewritten.  Column 0 is the row number.
	literal_columns = {index + 1 for index, _fieldname in value_columns}
	data = [
		[
			handle_html(value) if isinstance(value, str) and column not in literal_columns else value
			for column, value in enumerate(row)
		]
		for row in data
	]

	if file_format_type == "CSV":
		file_extension = "csv"
		content = get_csv_bytes([[protect_csv_marker(value) for value in row] for row in data], csv_params)
	elif file_format_type == "Excel":
		file_extension = "xlsx"
		styles = get_default_xlsx_styles(
			columns=[
				{"fieldname": "sr", "label": sr_label, "fieldtype": "Int"},
				*fields_info,
			],
			data=data[1:],
			has_total_row=bool(add_totals_row),
		)
		content = make_xlsx(data, LITERAL_SHEET_NAME, styles=styles).getvalue()
	else:
		frappe.throw(frappe._("Unsupported export format"), frappe.ValidationError)

	if not populate_response:
		return title, file_extension, content
	provide_binary_file(frappe._(title), file_extension, content)


def _datavault_export_query():
	from frappe.desk.utils import pop_csv_params

	form_params = _validated_form_params()
	form_params["limit_page_length"] = None
	form_params["as_list"] = True
	csv_params = pop_csv_params(form_params)
	form_params.pop("with_link_titles", None)
	export_in_background = int(form_params.pop("export_in_background", 0))
	prepared = _prepare_form_params(form_params)

	if export_in_background:
		user = frappe.session.user
		user_email = frappe.get_cached_value("User", user, "email")
		frappe.enqueue(
			"datavault.native_report_export.run_report_view_export_job",
			user_email=user_email,
			form_params=prepared,
			csv_params=csv_params,
			queue="long",
			now=frappe.flags.in_test,
		)
		frappe.msgprint(
			frappe._(
				"Your report is being generated in the background. You will receive an email on {0} with a download link once it is ready."
			).format(user_email)
		)
		return
	return _export_query(prepared, csv_params)


@frappe.whitelist()
@frappe.read_only()
def export_query():
	"""Delegate other DocTypes to Frappe and adapt only Datavault Entry."""

	if frappe.form_dict.get("doctype") != PRIMARY_DOCTYPE:
		from frappe.desk.reportview import export_query as native_export_query

		return native_export_query()
	return _datavault_export_query()


def run_report_view_export_job(user_email, form_params, csv_params):
	"""Run the same prepared export in Frappe's background email workflow."""

	from frappe.desk.utils import send_report_email

	title, file_extension, content = _export_query(form_params, csv_params, populate_response=False)
	send_report_email(user_email, title, file_extension, content, attached_to_name=title)
