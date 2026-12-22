"""Source-only regressions for field permissions in raw SQL search."""

from __future__ import annotations

import importlib
import sys
import types
import unittest

from datavault.datavault_config import PRIMARY_DOCTYPE, VALUE_FIELDS
from datavault.search_query import SearchNode, parse_query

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
			"datavault.case_folding",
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

		attached = engine._attach_values([{"name": "DER-1", "username": "USER-1", "password": "PASS-1"}])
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
			filter_groups={"conditions": [{"field": "password", "operator": "exact", "value": "secret"}]}
		)
		with self.assertRaises(self.frappe.PermissionError):
			filter_engine._where()

	def where(self, query, matches):
		"""Build the WHERE clause; ``matches`` maps a table to its number of matching names."""

		def sql(query, params=None, **kwargs):
			table = query.split(" FROM ")[1].split("`")[1]
			return [(f"{table}-{index}",) for index in range(matches.get(table, 0))]

		self.frappe.db.sql = sql
		return self.engine_module.SearchEngine(parse_query(query))._where()[0]

	def test_selective_terms_become_name_lists_that_indexes_can_serve(self):
		few, many = "tabUsername Datavault", "tabEmail Datavault"
		clause = self.where("abc", {few: 2})
		self.assertIn("`tabDatavault Entry`.`username` IN (", clause)
		self.assertNotIn("EXISTS", clause)
		self.assertNotIn("LIKE", clause)

		# With one part that indexes cannot serve, every Entry is read: no lists then.
		mixed = self.where("abc", {few: 2, many: 5000})
		self.assertNotIn("`username` IN (", mixed)
		self.assertIn("EXISTS", mixed)
		self.assertNotIn("`username` IN (", self.where("NOT username:abc", {few: 2}))

		# One selective side is enough for AND.
		self.assertIn("`username` IN (", self.where("username:abc AND email:x", {few: 2, many: 5000}))
		self.assertNotIn("`username` IN (", self.where("username:abc OR email:x", {few: 2, many: 5000}))

	def test_counting_stops_only_when_an_exact_total_is_not_needed(self):
		queries = []

		def sql(query, params=None, **kwargs):
			queries.append(query)
			return [(1001 if "LIMIT 1001" in query else 5000,)] if "COUNT(*)" in query else []

		self.frappe.db.sql = sql
		run = self.engine_module.execute_search
		exact = run()
		self.assertEqual((exact["total"], exact["total_is_exact"]), (5000, True))
		capped = run(exact_total=False)
		self.assertEqual((capped["total"], capped["total_is_exact"]), (1000, False))
		run(page=100, exact_total=False)
		self.assertTrue(any("LIMIT 2726" in query for query in queries), "paging must be able to go on")


if __name__ == "__main__":
	unittest.main()
