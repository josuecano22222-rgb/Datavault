"""Source-only regressions for field permissions in raw SQL search."""

from __future__ import annotations

import importlib
import sys
import types
import unittest

from datavault.datavault_config import PRIMARY_DOCTYPE, VALUE_FIELDS
from datavault.search_query import SearchNode

try:
	import frappe as _real_frappe
except ImportError:
	_real_frappe = None


@unittest.skipIf(_real_frappe is not None, "isolated source-only search permission stubs")
class SearchPermissionTests(unittest.TestCase):
	def setUp(self):
		self.names = (
			"frappe",
			"frappe.model",
			"datavault.api.security",
			"datavault.native_values",
			"datavault.search.engine",
		)
		self.old_modules = {name: sys.modules.get(name) for name in self.names}
		for name in self.names:
			sys.modules.pop(name, None)

		frappe = types.ModuleType("frappe")
		frappe.__path__ = []
		frappe.ValidationError = type("ValidationError", (Exception,), {})
		frappe.PermissionError = type("PermissionError", (Exception,), {})
		frappe.session = types.SimpleNamespace(user="test@example.com")
		frappe.conf = types.SimpleNamespace(db_type="mariadb")
		frappe.db = types.SimpleNamespace(db_type="mariadb", execution_timeout=None)
		frappe.build_match_conditions = lambda *args, **kwargs: ""
		frappe.has_permission = lambda *args, **kwargs: True

		def throw(message, exception=frappe.ValidationError, *args, **kwargs):
			raise exception(message)

		frappe.throw = throw

		def get_permitted_fields(doctype, **kwargs):
			if doctype == PRIMARY_DOCTYPE:
				return [
					"name",
					"type",
					"naming_series",
					"creation",
					"modified",
					"docstatus",
					*(field for field in VALUE_FIELDS if field != "password"),
				]
			for target_doctype, value_field, _, _ in VALUE_FIELDS.values():
				if target_doctype == doctype:
					return ["name", value_field]
			return ["name"]

		model = types.ModuleType("frappe.model")
		model.__path__ = []
		model.get_permitted_fields = get_permitted_fields
		frappe.model = model
		sys.modules["frappe"] = frappe
		sys.modules["frappe.model"] = model

		def get_list(doctype, fields=None, filters=None, **kwargs):
			if doctype == "Username Datavault":
				names = filters["name"][1]
				return [{"name": name, "username": f"raw-{name}"} for name in names]
			return []

		frappe.get_list = get_list
		self.frappe = frappe
		self.engine_module = importlib.import_module("datavault.search.engine")

	def tearDown(self):
		for name in self.names:
			sys.modules.pop(name, None)
		for name, module in self.old_modules.items():
			if module is not None:
				sys.modules[name] = module

	def test_restricted_value_column_is_not_selected_or_returned(self):
		engine = self.engine_module.SearchEngine()
		columns = engine._select_columns()
		self.assertFalse(any("password" in column for column in columns))
		self.assertTrue(any("username" in column for column in columns))

		attached = engine._attach_values(
			[{"name": "DER-1", "username": "USER-1", "password": "PASS-1"}]
		)
		self.assertEqual(attached[0]["username"], "raw-USER-1")
		self.assertIsNone(attached[0]["password"])
		self.assertTrue(attached[0]["password_unauthorized"])
		self.assertNotIn("password_name", attached[0])

	def test_explicit_password_search_and_filter_are_rejected(self):
		term_engine = self.engine_module.SearchEngine(
			SearchNode("term", field="password", value="secret"), scopes=["password"]
		)
		with self.assertRaises(self.frappe.PermissionError):
			term_engine._where()

		filter_engine = self.engine_module.SearchEngine(
			filter_groups={
				"conditions": [{"field": "password", "operator": "exact", "value": "secret"}]
			}
		)
		with self.assertRaises(self.frappe.PermissionError):
			filter_engine._where()


if __name__ == "__main__":
	unittest.main()
