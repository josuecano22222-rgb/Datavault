import ast
import json
import unittest
from pathlib import Path

from datavault import hooks


class ImportMetadataTests(unittest.TestCase):
	def test_datavault_provider_is_registered(self):
		self.assertEqual(
			hooks.data_import_providers["Datavault Entry"],
			"datavault.import_provider.DatavaultEntryImportProvider",
		)

	def test_datavault_runtime_overrides_are_registered(self):
		self.assertEqual(
			hooks.override_doctype_class["Data Import"],
			"datavault.import_runtime.DatavaultDataImport",
		)
		# Frappe v16's import_file is an internal CLI function, not an HTTP
		# endpoint. Do not turn it into a new whitelisted route through an override.
		self.assertNotIn(
			"frappe.core.doctype.data_import.data_import.import_file",
			hooks.override_whitelisted_methods,
		)
		self.assertEqual(
			hooks.override_whitelisted_methods[
				"frappe.core.doctype.data_export.exporter.export_data"
			],
			"datavault.legacy_export.export_data",
		)

	def test_internal_import_file_is_not_http_whitelisted(self):
		path = Path(__file__).resolve().parents[1] / "import_runtime.py"
		tree = ast.parse(path.read_text())
		function = next(
			node
			for node in tree.body
			if isinstance(node, ast.FunctionDef) and node.name == "import_file"
		)
		for decorator in function.decorator_list:
			target = decorator.func if isinstance(decorator, ast.Call) else decorator
			self.assertFalse(
				isinstance(target, ast.Attribute) and target.attr == "whitelist",
				"The internal CLI import function must not become an HTTP endpoint",
			)

	def test_entry_is_importable_without_disabling_standard_export(self):
		path = (
			Path(__file__).resolve().parents[1]
			/ "datavault"
			/ "doctype"
			/ "datavault_entry"
			/ "datavault_entry.json"
		)
		metadata = json.loads(path.read_text())
		self.assertEqual(metadata["allow_import"], 1)
		permission = metadata["permissions"][0]
		self.assertEqual(permission["import"], 1)
		self.assertEqual(permission["export"], 1)


if __name__ == "__main__":
	unittest.main()
