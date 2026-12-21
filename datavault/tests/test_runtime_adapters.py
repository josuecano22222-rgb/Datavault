"""Isolated tests for the Data Import and legacy Data Export adapters."""

from __future__ import annotations

import importlib
import json
import sys
import tempfile
import types
import unittest

from datavault.datavault_config import PRIMARY_DOCTYPE

try:
	import frappe as _real_frappe
except ImportError:
	_real_frappe = None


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


@unittest.skipIf(_real_frappe is not None, "isolated source-only runtime adapter stubs")
class RuntimeAdapterTests(unittest.TestCase):
	def setUp(self):
		self._old_modules = {
			name: module
			for name, module in sys.modules.items()
			if name == "frappe"
			or name.startswith("frappe.")
			or name in {"datavault.import_runtime", "datavault.legacy_export", "datavault.native_values"}
		}
		for name in list(sys.modules):
			if (
				name == "frappe"
				or name.startswith("frappe.")
				or name
				in {
					"datavault.import_runtime",
					"datavault.legacy_export",
					"datavault.native_values",
				}
			):
				sys.modules.pop(name, None)
		self.resolve_impl = lambda rows, fields: rows
		self._install_frappe()
		self.runtime = importlib.import_module("datavault.import_runtime")
		self.legacy = importlib.import_module("datavault.legacy_export")

	def tearDown(self):
		for name in list(sys.modules):
			if (
				name == "frappe"
				or name.startswith("frappe.")
				or name
				in {
					"datavault.import_runtime",
					"datavault.legacy_export",
					"datavault.native_values",
				}
			):
				sys.modules.pop(name, None)
		sys.modules.update(self._old_modules)

	def _install_frappe(self):
		def whitelist(*args, **kwargs):
			if args and callable(args[0]):
				return args[0]
			return lambda function: function

		def parse_json(value):
			if value in (None, ""):
				return None
			return json.loads(value) if isinstance(value, str) else value

		frappe = _module("frappe", package=True)
		frappe._dict = _Dict
		frappe.whitelist = whitelist
		frappe.parse_json = parse_json
		frappe.session = _Dict(user="test@example.com")
		frappe.permissions = types.SimpleNamespace(can_export=lambda *args, **kwargs: True)
		frappe.db = types.SimpleNamespace(get_table_columns=lambda doctype: [])
		frappe.get_list = lambda *args, **kwargs: []
		frappe.qb = types.SimpleNamespace()
		frappe.new_doc = lambda *args, **kwargs: _Dict()
		frappe.set_user_lang = lambda *args, **kwargs: None

		def cint(value):
			try:
				return int(value)
			except (TypeError, ValueError):
				try:
					return int(float(value))
				except (TypeError, ValueError):
					return 0

		_module("frappe.utils", cint=cint, cstr=str)
		_module("frappe.core", package=True)
		_module("frappe.core.doctype", package=True)
		_module("frappe.core.doctype.data_import", package=True)
		_module("frappe.core.doctype.data_export", package=True)
		_module("frappe.core.doctype.access_log", package=True)

		class NativeDataImport:
			def get_importer(self):
				return "native-importer"

		class ImportFile:
			def read_content(self, content, extension):
				return ["native", content, extension]

		class Importer:
			pass

		class NativeDataExporter:
			pass

		_module(
			"frappe.core.doctype.data_import.data_import",
			DataImport=NativeDataImport,
			import_file=lambda **kwargs: ("native-import", kwargs),
		)
		_module(
			"frappe.core.doctype.data_import.importer",
			ImportFile=ImportFile,
			Importer=Importer,
			UPSERT="Insert or Update Records",
		)
		_module(
			"frappe.core.doctype.data_export.exporter",
			DataExporter=NativeDataExporter,
		)
		_module(
			"frappe.core.doctype.access_log.access_log",
			make_access_log=lambda **kwargs: None,
		)
		_module("frappe.model", package=True)
		_module("frappe.model.utils", is_virtual_doctype=lambda doctype: False)
		_module("frappe.query_builder", DocType=lambda doctype: None)
		_module(
			"datavault.native_values",
			resolve_entry_rows=lambda rows, fields: self.resolve_impl(rows, fields),
		)

	def test_import_factory_is_scoped_to_datavault_entry(self):
		doc = object.__new__(self.runtime.DatavaultDataImport)
		doc.reference_doctype = PRIMARY_DOCTYPE
		doc.use_csv_sniffer = False
		sentinel = object()
		self.runtime.DatavaultImporter = lambda *args, **kwargs: sentinel
		self.assertIs(doc.get_importer(), sentinel)
		doc.reference_doctype = "Other DocType"
		self.assertEqual(doc.get_importer(), "native-importer")

	def test_csv_reader_preserves_password_whitespace(self):
		import_file = object.__new__(self.runtime.DatavaultImportFile)
		import_file.custom_delimiters = False
		import_file.delimiter_options = None
		import_file.use_sniffer = False
		rows = import_file.read_content('Username,Password\r\nalice,"  secret  "\r\n', "csv")
		self.assertEqual(rows[1][1], "  secret  ")

	def test_zero_custom_delimiter_flag_does_not_force_delimiter(self):
		import_file = object.__new__(self.runtime.DatavaultImportFile)
		import_file.custom_delimiters = "0"
		import_file.delimiter_options = ";"
		import_file.use_sniffer = False
		rows = import_file.read_content("Username,Password\nalice,secret\n", "csv")
		self.assertEqual(rows[1], ["alice", "secret"])

	def test_unsupported_reader_delegates_to_frappe(self):
		import_file = object.__new__(self.runtime.DatavaultImportFile)
		result = import_file.read_content(b"txt", "txt")
		self.assertEqual(result, ["native", b"txt", "txt"])

	def test_console_local_file_read_preserves_binary_and_csv_bytes(self):
		import_file = object.__new__(self.runtime.DatavaultImportFile)
		import_file.console = True
		import_file.custom_delimiters = False
		import_file.delimiter_options = None
		import_file.use_sniffer = False
		with tempfile.NamedTemporaryFile(suffix=".xlsx") as file:
			payload = b"PK\x03\x04\x00\xffbinary"
			file.write(payload)
			file.flush()
			content, extension = import_file.read_file(file.name)
			self.assertEqual(content, payload)
			self.assertEqual(extension, "xlsx")

		with tempfile.NamedTemporaryFile(suffix=".csv") as file:
			file.write(b'Username,Password\r\nalice,"  secret  "\r\n')
			file.flush()
			content, extension = import_file.read_file(file.name)
			rows = import_file.read_content(content, extension)
			self.assertEqual(rows[1][1], "  secret  ")

	def test_spreadsheet_numeric_cells_are_normalized_before_stringification(self):
		base_import_file = self.runtime.DatavaultImportFile.__bases__[0]
		base_import_file.read_content = lambda self, content, extension: [[123.0, "123.0", "  secret  "]]
		import_file = object.__new__(self.runtime.DatavaultImportFile)
		for extension in ("xlsx", "xls"):
			with self.subTest(extension=extension):
				rows = import_file.read_content(b"spreadsheet", extension)
				self.assertEqual(rows, [[123, "123.0", "  secret  "]])
				self.assertEqual(str(rows[0][0]), "123")

	def test_legacy_export_resolves_selected_values_before_writing(self):
		exporter = object.__new__(self.legacy.DatavaultLegacyExporter)
		exporter.doctype = PRIMARY_DOCTYPE
		exporter.parent_doctype = PRIMARY_DOCTYPE
		exporter.template = False
		exporter.with_data = True
		exporter.filters = {}
		exporter.all_doctypes = False
		exporter.docs_to_export = {}
		exporter.columns = ["name", "username", "password"]
		exporter.column_start_end = {(PRIMARY_DOCTYPE, None): _Dict(start=0, end=3)}
		writer = types.SimpleNamespace(
			rows=[], writerow=lambda row: writer.rows.append(row), getvalue=lambda: ""
		)
		exporter.writer = writer
		exporter.file_type = "CSV"

		def add_data_row(self, rows, doctype, parentfield, doc, row_index):
			rows.append([doc.get("name"), doc.get("username"), doc.get("password")])

		exporter.add_data_row = types.MethodType(add_data_row, exporter)
		self.legacy.frappe.get_list = lambda *args, **kwargs: [
			_Dict(name="DER-0001", username="USER-1", password="PASS-1")
		]

		def resolve(rows, fields):
			self.assertEqual(fields, ["username", "password"])
			return [_Dict(name=row["name"], username="raw-user", password=None) for row in rows]

		self.resolve_impl = resolve
		exporter.add_data()
		self.assertEqual(writer.rows, [["DER-0001", "raw-user", None]])

	def test_legacy_export_delegates_other_doctypes(self):
		calls = []

		def native(**kwargs):
			calls.append(kwargs)
			return "native-export"

		self.legacy._native_export_data = lambda: native
		result = self.legacy.export_data(doctype="Other DocType", file_type="XLSX")
		self.assertEqual(result, "native-export")
		self.assertEqual(calls[0]["doctype"], "Other DocType")
		self.assertEqual(calls[0]["file_type"], "XLSX")


if __name__ == "__main__":
	unittest.main()
