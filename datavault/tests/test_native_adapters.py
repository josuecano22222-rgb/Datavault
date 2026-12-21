"""Focused native-adapter tests with an isolated Frappe boundary.

The stubs are used only in source-only environments.  Bench integration tests
remain in the other test modules and are skipped when Frappe is unavailable.
"""

from __future__ import annotations

import importlib
import json
import sys
import types
import unittest
from pathlib import Path

from datavault.datavault_config import PRIMARY_DOCTYPE, VALUE_FIELDS

try:
	import frappe as _real_frappe
except ImportError:
	_real_frappe = None


_APP_MODULES = {
	"datavault.native_export",
	"datavault.native_report_export",
	"datavault.native_values",
	"datavault.printing",
}


class _Dict(dict):
	def __getattr__(self, key):
		return self.get(key)

	def __setattr__(self, key, value):
		self[key] = value


def _module(name, *, package=False, **attributes):
	module = types.ModuleType(name)
	if package:
		module.__path__ = []
	for key, value in attributes.items():
		setattr(module, key, value)
	sys.modules[name] = module
	if "." in name:
		parent_name, child_name = name.rsplit(".", 1)
		parent = sys.modules.get(parent_name)
		if parent is not None:
			setattr(parent, child_name, module)
	return module


@unittest.skipIf(_real_frappe is not None, "isolated source-only Frappe stubs")
class NativeAdapterTests(unittest.TestCase):
	def setUp(self):
		self._old_modules = {
			name: module
			for name, module in sys.modules.items()
			if name == "frappe" or name.startswith("frappe.") or name in _APP_MODULES
		}
		for name in _APP_MODULES:
			sys.modules.pop(name, None)
		self.seen = {}
		self._install_frappe()
		self.native_export = importlib.import_module("datavault.native_export")
		self.native_report = importlib.import_module("datavault.native_report_export")
		self.printing = importlib.import_module("datavault.printing")

	def tearDown(self):
		for name in list(sys.modules):
			if name == "frappe" or name.startswith("frappe.") or name in _APP_MODULES:
				sys.modules.pop(name, None)
		sys.modules.update(self._old_modules)

	def _install_frappe(self):
		seen = self.seen

		def parse_json(value):
			if value is None or value == "":
				return None
			return json.loads(value) if isinstance(value, str) else value

		def throw(message, exception=Exception, *args, **kwargs):
			raise exception(message)

		def decorator(*args, **kwargs):
			if args and callable(args[0]):
				return args[0]
			return lambda function: function

		frappe = _module("frappe", package=True)
		frappe._dict = _Dict
		frappe._ = lambda value, *args, **kwargs: value
		frappe.parse_json = parse_json
		frappe.throw = throw
		frappe.whitelist = decorator
		frappe.read_only = decorator
		frappe.ValidationError = type("ValidationError", (Exception,), {})
		frappe.PermissionError = type("PermissionError", (Exception,), {})
		frappe.DoesNotExistError = type("DoesNotExistError", (Exception,), {})
		frappe.flags = _Dict(in_test=True)
		frappe.session = _Dict(user="admin@example.com")
		frappe.local = _Dict(lang="en", form_dict=_Dict())
		frappe.form_dict = frappe.local.form_dict
		frappe.permissions = types.SimpleNamespace(can_export=lambda *args, **kwargs: True)
		frappe.db = types.SimpleNamespace(get_list=lambda *args, **kwargs: [])

		def get_list(doctype, fields=None, filters=None, **kwargs):
			if doctype == "URL Datavault":
				return [_Dict(name="URL-1", url_name="https://example.test")]
			if doctype == "Password Datavault":
				return [_Dict(name="PASS-1", password="  secret  ")]
			return []

		frappe.get_list = get_list
		frappe.has_permission = lambda *args, **kwargs: True
		frappe.get_cached_value = lambda *args, **kwargs: "admin@example.com"
		frappe.enqueue = lambda *args, **kwargs: seen.setdefault("enqueue", (args, kwargs))
		frappe.msgprint = lambda *args, **kwargs: None

		_module("frappe.core", package=True)
		_module("frappe.core.doctype", package=True)
		_module("frappe.core.doctype.data_import", package=True)
		_module("frappe.core.doctype.access_log", package=True)
		_module(
			"frappe.core.doctype.access_log.access_log",
			make_access_log=lambda **kwargs: seen.setdefault("access_log", kwargs),
		)

		def get_permitted_fields(doctype, **kwargs):
			if doctype == PRIMARY_DOCTYPE:
				return ["name", "owner", "type", "naming_series", *VALUE_FIELDS]
			for target_doctype, value_field, _, _ in VALUE_FIELDS.values():
				if target_doctype == doctype:
					return ["name", "owner", value_field]
			return ["name", "owner"]

		_module("frappe.model", package=True, get_permitted_fields=get_permitted_fields)
		_module("frappe.model.utils", package=True)
		_module("frappe.model.utils.user_settings", get_user_settings=lambda doctype: "{}")
		_module("frappe.utils", package=True)
		_module("frappe.utils.csvutils")
		_module("frappe.utils.xlsxutils")
		_module("frappe.desk", package=True)

		class Exporter:
			def get_all_exportable_fields(self):
				return {}

			def get_exportable_fields(self, doctype, fieldnames):
				return [
					_Dict(parent=doctype, fieldname=fieldname, fieldtype="Data", label=fieldname)
					for fieldname in fieldnames
					if fieldname != "entry_name"
				]

		_module(
			"frappe.core.doctype.data_import.exporter",
			Exporter=Exporter,
			get_export_filters=lambda doctype, filters=None: filters,
		)

		reportview = _module("frappe.desk.reportview")
		reportview.clean_params = lambda data: [
			data.pop(key, None)
			for key in ("cmd", "data", "ignore_permissions", "view", "user", "csrf_token", "join")
		]

		def parse_request(data):
			for key in ("filters", "or_filters", "fields"):
				if isinstance(data.get(key), str) and data[key]:
					data[key] = json.loads(data[key])

		reportview.parse_json = parse_request
		reportview.validate_args = lambda data: data
		reportview.export_query = lambda: "native-delegate"
		reportview._restrict_to_names = lambda form, doctype, names: form.__setitem__(
			"filters", [*(form.get("filters") or []), ["name", "in", names]]
		)
		reportview._reorder_by_visible_names = lambda rows, *args: rows
		reportview.append_totals_row = lambda rows: rows

		def get_field_info(fields, doctype):
			result = []
			for field in fields:
				if not isinstance(field, str):
					result.append(
						{
							"fieldname": "aggregate",
							"label": "Count",
							"fieldtype": "Int",
							"translatable": False,
							"options": None,
						}
					)
					continue
				key = field.split(" as ", 1)[0]
				normalized = key.replace("`", "")
				if normalized == "name":
					label, fieldname, fieldtype = "ID", "name", "Data"
				elif normalized.endswith(".owner") or normalized == "owner":
					label, fieldname, fieldtype = "Owner", "owner", "Data"
				elif key in {"url_name", "password", "type"}:
					label = {"url_name": "Url Name", "password": "Password", "type": "Type"}[key]
					fieldname = key
					fieldtype = "Link" if key != "type" else "Select"
				else:
					label, fieldname, fieldtype = key, key, "Data"
				result.append(
					{
						"fieldname": fieldname,
						"label": label,
						"fieldtype": fieldtype,
						"translatable": False,
						"options": None,
					}
				)
			return result

		reportview.get_field_info = get_field_info

		def handle_duration(doctype, data, fields):
			seen["duration_fields"] = list(fields)
			return data

		reportview.handle_duration_fieldtype_values = handle_duration

		desk_utils = _module("frappe.desk.utils")

		def get_csv_bytes(data, csv_params):
			seen["csv_data"] = data
			return b"csv-bytes"

		desk_utils.get_csv_bytes = get_csv_bytes
		desk_utils.provide_binary_file = lambda *args: seen.setdefault("binary_response", args)
		desk_utils.pop_csv_params = lambda form: {}
		desk_utils.send_report_email = lambda *args, **kwargs: seen.setdefault("email", (args, kwargs))

		class DatabaseQuery:
			def __init__(self, doctype):
				self.doctype = doctype
				self.fields = []

			def execute(self, **kwargs):
				self.fields = list(kwargs["fields"])
				seen["query_fields"] = self.fields
				seen["query_kwargs"] = kwargs
				row = []
				for field in self.fields:
					if field == "name":
						value = "DER-0001"
					elif field.replace("`", "").endswith(".owner"):
						value = "admin@example.com"
					elif field == "url_name":
						value = "URL-1"
					elif field == "password":
						value = "PASS-1"
					elif field == "type":
						value = "USERNAME_PASSWORD"
					else:
						value = None
					row.append(value)
				return [row]

		_module("frappe.model.qb_query", DatabaseQuery=DatabaseQuery)
		xlsx = sys.modules["frappe.utils.xlsxutils"]
		xlsx.handle_html = lambda value: value
		xlsx.get_default_xlsx_styles = lambda **kwargs: kwargs
		xlsx.make_xlsx = lambda *args, **kwargs: types.SimpleNamespace(getvalue=lambda: b"xlsx-bytes")

	def test_virtual_entry_id_and_link_projections_are_explicit(self):
		exporter = object.__new__(self.native_export.DatavaultEntryExporter)
		exporter.doctype = PRIMARY_DOCTYPE
		fields = exporter.get_exportable_fields(
			PRIMARY_DOCTYPE, ["name", "entry_name", "url_name", "entry_name"]
		)
		self.assertEqual([field.fieldname for field in fields], ["name", "entry_name", "url_name"])
		self.assertEqual(
			exporter._parent_field(_Dict(parent=PRIMARY_DOCTYPE, fieldname="entry_name")),
			"`tabDatavault Entry`.`name` as entry_name",
		)
		self.assertEqual(
			exporter._parent_field(_Dict(parent=PRIMARY_DOCTYPE, fieldname="url_name")),
			"`tabDatavault Entry`.`url_name`",
		)

	def test_unauthorized_export_column_is_removed_before_native_filtering(self):
		self.native_export.get_permitted_fields = lambda doctype, **kwargs: (
			["name", "url_name"]
			if doctype == "Password Datavault"
			else ["name", "owner", "url_name", "password"]
		)
		self.native_export.frappe.has_permission = lambda doctype, **kwargs: doctype != "Password Datavault"
		fields = self.native_export.permitted_export_fields(
			{PRIMARY_DOCTYPE: ["name", "url_name", "password"]}
		)
		self.assertEqual(fields[PRIMARY_DOCTYPE], ["name", "url_name"])

	def test_report_projection_and_labels_stay_aligned(self):
		self.native_report.can_read_entry_value = lambda fieldname: fieldname != "password"
		query, labels = self.native_report.prepare_report_fields(
			["name", "url_name.url_name", "`tabDatavault Entry`.`password`", "type"]
		)
		self.assertEqual(query, ["name", "url_name", "type"])
		self.assertEqual(labels, ["name", "url_name", "type"])
		self.assertEqual(
			self.native_report._append_owner_field("name", "Owner"),
			["name", "Owner"],
		)

	def test_report_drops_unrecognized_specialized_projections(self):
		unsafe_fields = [
			"url_name.name",
			"url_name.*",
			"password.name",
			"count(password)",
			{"SUM": "`tabDatavault Entry`.`password`", "as": "total"},
			{"`tabDatavault Entry`.`password`": "name"},
			{"SUM": "password"},
			"tabPassword Datavault.name",
		]
		for field in unsafe_fields:
			with self.subTest(field=field):
				query, labels = self.native_report.prepare_report_fields(["name", field])
				self.assertEqual(query, ["name"])
				self.assertEqual(labels, ["name"])

	def test_report_csv_uses_values_labels_owner_and_safe_duration_fields(self):
		form = _Dict(
			doctype=PRIMARY_DOCTYPE,
			fields=["name", "url_name.url_name", "password.password"],
			_datavault_label_fields=["name", "url_name", "password"],
			file_format_type="CSV",
			title="Entries",
			report_name="Entry report",
			filters=[],
			or_filters=[],
			as_list=True,
		)
		title, extension, content = self.native_report._export_query(form, {}, populate_response=False)
		self.assertEqual((title, extension, content), ("Entries", "csv", b"csv-bytes"))
		self.assertEqual(self.seen["csv_data"][0], ["Sr", "ID", "Url Name", "Password", "Owner"])
		self.assertEqual(
			self.seen["csv_data"][1],
			[1, "DER-0001", "https://example.test", "  secret  ", "admin@example.com"],
		)
		self.assertEqual(
			self.seen["duration_fields"],
			["name", "url_name", "password", "`tabDatavault Entry`.`owner`"],
		)

	def _html_like_report(self, file_format_type):
		def get_list(doctype, fields=None, filters=None, **kwargs):
			if doctype == "URL Datavault":
				return [_Dict(name="URL-1", url_name="https://example.test/?q=<b>x</b>")]
			if doctype == "Password Datavault":
				return [_Dict(name="PASS-1", password="p<b>ss")]
			return []

		self.native_report.frappe.get_list = get_list
		xlsx = sys.modules["frappe.utils.xlsxutils"]
		xlsx.handle_html = lambda value: value.replace("<", "").replace(">", "") + "|converted"

		def make_xlsx(data, sheet_name, **kwargs):
			self.seen["xlsx"] = (data, sheet_name)
			return types.SimpleNamespace(getvalue=lambda: b"xlsx-bytes")

		xlsx.make_xlsx = make_xlsx
		form = _Dict(
			doctype=PRIMARY_DOCTYPE,
			fields=["name", "url_name", "password", "type"],
			file_format_type=file_format_type,
			title="Entries",
			filters=[],
			as_list=True,
		)
		self.native_report._export_query(form, {}, populate_response=False)

	def test_report_exports_keep_html_like_values_literal(self):
		for file_format_type in ("CSV", "Excel"):
			with self.subTest(file_format_type=file_format_type):
				self._html_like_report(file_format_type)
				if file_format_type == "CSV":
					row = self.seen["csv_data"][1]
				else:
					data, sheet_name = self.seen["xlsx"]
					row = data[1]
					# Any other name makes Frappe's writer convert every cell again.
					self.assertEqual(sheet_name, "Data Export")
				self.assertEqual(row[2:4], ["https://example.test/?q=<b>x</b>", "p<b>ss"])
				# Ordinary columns keep Frappe's native conversion.
				self.assertEqual(row[1], "DER-0001|converted")
				self.assertEqual(row[4], "USERNAME_PASSWORD|converted")

	def test_data_import_excel_export_keeps_values_literal(self):
		xlsx = sys.modules["frappe.utils.xlsxutils"]
		calls = []

		def make_xlsx(data, sheet_name, **kwargs):
			calls.append((data, sheet_name))
			return types.SimpleNamespace(getvalue=lambda: b"xlsx-bytes")

		xlsx.make_xlsx = make_xlsx
		exporter = object.__new__(self.native_export.DatavaultEntryExporter)
		exporter.doctype = PRIMARY_DOCTYPE
		exporter.file_type = "Excel"
		exporter.fields = []
		exporter.get_csv_array_for_export = lambda: [["Username"], ["a<b>c"]]
		exporter.build_response()
		self.assertEqual(calls, [([["Username"], ["a<b>c"]], "Data Export")])
		self.assertEqual(self.seen["binary_response"], (PRIMARY_DOCTYPE, "xlsx", b"xlsx-bytes"))

	def test_report_execution_strips_serialized_permission_bypass_flags(self):
		form = _Dict(
			doctype=PRIMARY_DOCTYPE,
			fields=["name"],
			file_format_type="CSV",
			title="Entries",
			report_name="Entry report",
			filters=[],
			or_filters=[],
			as_list=True,
			ignore_permissions=True,
			ignore_user_permissions=True,
			user="other@example.test",
			join="inner join",
		)
		self.native_report._export_query(form, {}, populate_response=False)
		kwargs = self.seen["query_kwargs"]
		self.assertNotIn("ignore_permissions", kwargs)
		self.assertNotIn("ignore_user_permissions", kwargs)
		self.assertNotIn("user", kwargs)
		self.assertNotIn("join", kwargs)

	def test_background_job_accepts_plain_dict_and_delegates_other_doctypes(self):
		form = {
			"doctype": PRIMARY_DOCTYPE,
			"fields": ["name", "url_name"],
			"_datavault_label_fields": ["name", "url_name"],
			"file_format_type": "CSV",
			"title": "Entries",
			"report_name": "Entry report",
			"filters": [],
			"or_filters": [],
			"as_list": True,
		}
		self.native_report.run_report_view_export_job("user@example.test", form, {})
		self.assertEqual(self.seen["email"][0][0], "user@example.test")
		self.assertEqual(self.seen["email"][0][1], "Entries")

		self.native_report.frappe.form_dict = _Dict(doctype="Other DocType")
		self.assertEqual(self.native_report.export_query(), "native-delegate")

	def test_background_request_preserves_prepared_labels(self):
		self.native_report.frappe.local.form_dict = _Dict(
			doctype=PRIMARY_DOCTYPE,
			fields=json.dumps(["name", "url_name.url_name"]),
			filters="[]",
			file_format_type="CSV",
			export_in_background="1",
			ignore_permissions="1",
			report_name="r",
		)
		self.native_report.frappe.form_dict = self.native_report.frappe.local.form_dict
		self.native_report._datavault_export_query()
		_, kwargs = self.seen["enqueue"]
		prepared = kwargs["form_params"]
		self.assertEqual(prepared["fields"], ["name", "url_name"])
		self.assertEqual(prepared["_datavault_label_fields"], ["name", "url_name"])
		self.assertNotIn("ignore_permissions", prepared)
		self.assertTrue(kwargs["now"])

	def test_link_resolution_is_batched_and_never_falls_back_to_link_names(self):
		calls = []

		def get_list(doctype, fields=None, filters=None, **kwargs):
			calls.append((doctype, filters))
			if doctype == "Password Datavault":
				return [_Dict(name="PASS-1", password="  secret  ")]
			return []

		self.native_export.frappe.get_list = get_list
		rows = [
			{"name": "DER-0001", "password": "PASS-1"},
			{"name": "DER-0002", "password": "PRIVATE-1"},
		]
		resolved = self.native_export.resolve_entry_rows(rows, ["password"])
		self.assertEqual(resolved[0]["password"], "  secret  ")
		self.assertIsNone(resolved[1]["password"])
		self.assertTrue(resolved[1]["password_unauthorized"])
		# The query rows still contain Link IDs; resolution does not mutate them.
		self.assertEqual(rows[0]["password"], "PASS-1")
		self.assertEqual(rows[1]["password"], "PRIVATE-1")
		self.assertEqual(len(calls), 1)

	def test_entry_field_permission_blocks_resolution_and_link_fallback(self):
		native_values = importlib.import_module("datavault.native_values")
		native_values.can_read_entry_value = lambda fieldname: fieldname != "password"
		self.native_export.frappe.get_list = lambda *args, **kwargs: self.fail("unauthorized lookup")
		rows = [{"name": "DER-0001", "password": "PASS-1"}]
		resolved = self.native_export.resolve_entry_rows(rows, ["password"])
		self.assertIsNone(resolved[0]["password"])
		self.assertTrue(resolved[0]["password_unauthorized"])
		self.assertNotIn("password_name", resolved[0])
		self.assertEqual(rows[0]["password"], "PASS-1")

	def test_empty_field_selection_does_not_fetch_any_values(self):
		self.native_export.frappe.get_list = lambda *args, **kwargs: self.fail("unexpected lookup")
		rows = [{"name": "DER-0001", "password": "PASS-1"}]
		resolved = self.native_export.resolve_entry_rows(rows, [])
		self.assertEqual(resolved, rows)

	def test_report_values_are_blank_when_target_record_is_not_readable(self):
		self.native_report.frappe.get_list = lambda *args, **kwargs: []
		rows = [["DER-0001", "URL-1", "PASS-1"]]
		resolved = self.native_report._resolve_report_values(rows, [(1, "url_name"), (2, "password")])
		self.assertEqual(resolved, [["DER-0001", None, None]])

	def test_print_context_preserves_password_and_omits_unavailable_values(self):
		def get_list(doctype, fields=None, filters=None, **kwargs):
			if doctype == "Password Datavault":
				return [_Dict(name=filters["name"], password="  secret  ")]
			if doctype == "URL Datavault":
				return [_Dict(name=filters["name"], url_name="https://example.test")]
			return []

		self.printing.frappe.get_list = get_list
		doc = _Dict(
			name="DER-0001",
			type="URL_USERNAME_PASSWORD",
			url_name="URL-1",
			username=None,
			password="PASS-1",
		)
		context = self.printing.get_entry_print_context(doc)
		self.assertEqual(context["values"]["password"], "  secret  ")
		self.assertEqual(context["values"]["url_name"], "https://example.test")

		doc.password = "PRIVATE-1"
		self.printing.frappe.get_list = lambda *args, **kwargs: []
		context = self.printing.get_entry_print_context(doc)
		self.assertIsNone(context["values"]["password"])
		self.assertTrue(context["unauthorized"])
		self.assertNotIn("password", {row["fieldname"] for row in context["rows"]})

	def test_print_omits_field_level_unauthorized_values_without_lookup(self):
		self.printing.can_read_entry_value = lambda fieldname: fieldname != "password"
		self.printing.frappe.get_list = lambda *args, **kwargs: self.fail("unauthorized lookup")
		context = self.printing.get_entry_print_context(
			_Dict(type="USERNAME_PASSWORD", username=None, password="PRIVATE-1")
		)
		self.assertIsNone(context["values"]["password"])
		self.assertTrue(context["unauthorized"])
		self.assertNotIn("password", {row["fieldname"] for row in context["rows"]})

	def test_print_template_hook_is_scoped_to_the_entry_format(self):
		jenv = types.SimpleNamespace(from_string=lambda source: source)
		selected = self.printing.get_print_format_template(
			jenv, _Dict(doc_type=PRIMARY_DOCTYPE, name="Datavault Entry Values")
		)
		self.assertIn("datavault-print", selected)
		self.assertIsNone(
			self.printing.get_print_format_template(
				jenv, _Dict(doc_type=PRIMARY_DOCTYPE, name="Another Format")
			)
		)
		self.assertIsNone(
			self.printing.get_print_format_template(
				jenv, _Dict(doc_type="Other DocType", name="Datavault Entry Values")
			)
		)

	def test_invalid_legacy_type_does_not_fetch_specialized_values(self):
		self.printing.frappe.get_list = lambda *args, **kwargs: self.fail("unexpected value query")
		context = self.printing.get_entry_print_context(
			_Dict(name="DER-OLD", type="NOT_A_TYPE", url_name="URL-1", password="PASS-1")
		)
		self.assertEqual(context["rows"], [])
		self.assertTrue(all(value is None for value in context["values"].values()))


class PrintFormatTests(unittest.TestCase):
	def test_module_file_json_and_template_agree(self):
		root = Path(__file__).resolve().parents[1] / "datavault" / "print_format" / "datavault_entry_values"
		template = (root / "datavault_entry_values.html").read_text()
		metadata = json.loads((root / "datavault_entry_values.json").read_text())
		entry_metadata = json.loads(
			(
				Path(__file__).resolve().parents[1]
				/ "datavault"
				/ "doctype"
				/ "datavault_entry"
				/ "datavault_entry.json"
			).read_text()
		)
		self.assertEqual(entry_metadata["default_print_format"], metadata["name"])
		self.assertEqual(metadata["doc_type"], PRIMARY_DOCTYPE)
		self.assertEqual(metadata["doctype"], "Print Format")
		self.assertEqual(metadata["print_format_for"], "DocType")
		self.assertEqual(metadata["print_format_type"], "Jinja")
		self.assertEqual(metadata["html"], template)
		self.assertTrue((root / "datavault_entry_values.html").is_file())

	def test_template_renders_plaintext_password_whitespace(self):
		try:
			from jinja2 import Environment
		except ImportError:
			self.skipTest("Jinja2 is not installed")
		root = Path(__file__).resolve().parents[1] / "datavault" / "print_format" / "datavault_entry_values"
		environment = Environment(autoescape=True)
		environment.globals["_"] = lambda value: value
		rendered = environment.from_string((root / "datavault_entry_values.html").read_text()).render(
			doc=_Dict(
				name="DER-0001",
				type="USERNAME_PASSWORD",
				naming_series="DER-.####",
				datavault_print_rows=[
					{"label": "Username", "value": "alice"},
					{"label": "Password", "value": "  secret  "},
				],
				datavault_print_unauthorized=False,
			)
		)
		self.assertIn("  secret  ", rendered)
		self.assertIn("DER-0001", rendered)


if __name__ == "__main__":
	unittest.main()
