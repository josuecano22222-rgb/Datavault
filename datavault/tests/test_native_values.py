"""Contract tests for Frappe field-permission metadata boundaries."""

from __future__ import annotations

import importlib
import sys
import types
import unittest

from datavault.datavault_config import PRIMARY_DOCTYPE, VALUE_FIELDS

try:
	import frappe as _real_frappe
except ImportError:
	_real_frappe = None


@unittest.skipIf(_real_frappe is not None, "isolated source-only native value stubs")
class NativeValuePermissionTests(unittest.TestCase):
	def setUp(self):
		self.names = ("frappe", "frappe.model", "datavault.native_values")
		self.old_modules = {name: sys.modules.get(name) for name in self.names}
		for name in self.names:
			sys.modules.pop(name, None)
		self.permitted = {}
		self.read_doctypes = set()
		self.metadata_error = None
		self.target_queries = []

		frappe = types.ModuleType("frappe")
		frappe.PermissionError = type("PermissionError", (Exception,), {})
		frappe.has_permission = lambda doctype, **kwargs: doctype in self.read_doctypes
		frappe.get_list = lambda *args, **kwargs: self.target_queries.append((args, kwargs)) or []

		def get_permitted_fields(doctype, **kwargs):
			if self.metadata_error:
				raise self.metadata_error
			return self.permitted.get(doctype, [])

		frappe.get_permitted_fields = get_permitted_fields
		model = types.ModuleType("frappe.model")
		model.get_permitted_fields = get_permitted_fields
		frappe.model = model
		sys.modules["frappe"] = frappe
		sys.modules["frappe.model"] = model
		self.frappe = frappe
		self.native_values = importlib.import_module("datavault.native_values")

	def tearDown(self):
		for name in self.names:
			sys.modules.pop(name, None)
		for name, module in self.old_modules.items():
			if module is not None:
				sys.modules[name] = module

	def test_entry_and_target_field_permissions_are_both_required(self):
		password_doctype = VALUE_FIELDS["password"][0]
		self.permitted = {
			PRIMARY_DOCTYPE: ["name", "password"],
			password_doctype: ["name"],
		}
		self.read_doctypes = {PRIMARY_DOCTYPE, password_doctype}
		self.assertFalse(self.native_values.can_read_entry_value("password"))
		self.permitted[password_doctype].append("password")
		self.assertTrue(self.native_values.can_read_entry_value("password"))
		self.permitted[PRIMARY_DOCTYPE] = ["name"]
		self.assertFalse(self.native_values.can_read_entry_value("password"))

	def test_direct_resolver_rechecks_entry_field_permission(self):
		password_doctype = VALUE_FIELDS["password"][0]
		self.permitted = {
			PRIMARY_DOCTYPE: ["name"],
			password_doctype: ["name", "password"],
		}
		self.read_doctypes = {PRIMARY_DOCTYPE, password_doctype}
		self.assertEqual(self.native_values.resolve_link_values("password", ["PASS-1"]), {})
		self.assertEqual(self.target_queries, [])

	def test_default_only_and_core_metadata_fallbacks_are_not_misread(self):
		# Frappe returns default fields for a default-only DocType and valid
		# columns for core doctypes.  The wrapper must preserve that native
		# metadata contract instead of inventing a universal deny rule.
		self.permitted = {
			PRIMARY_DOCTYPE: ["name"],
			"Core Doctype": ["name", "core_value"],
		}
		self.assertEqual(
			self.native_values.permitted_entry_fields(("name", "type")), ("name",)
		)
		self.assertEqual(
			self.native_values.permitted_fields("Core Doctype"), {"name", "core_value"}
		)

	def test_select_only_permission_does_not_grant_value_reads(self):
		password_doctype = VALUE_FIELDS["password"][0]
		self.permitted = {password_doctype: ["name", "password"]}
		# A select-only user has no read permission even if metadata contains
		# the field; can_read_value must require the read DocType permission.
		self.assertFalse(self.native_values.can_read_value("password"))

	def test_metadata_errors_fail_closed(self):
		self.metadata_error = self.frappe.PermissionError("metadata unavailable")
		self.assertEqual(self.native_values.permitted_fields(PRIMARY_DOCTYPE), set())
		self.assertFalse(self.native_values.can_read_value("password"))


if __name__ == "__main__":
	unittest.main()
