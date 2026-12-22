"""Source-only field-permission regressions for specialized value APIs."""

from __future__ import annotations

import importlib
import sys
import types
import unittest

try:
	import frappe as _real_frappe
except ImportError:
	_real_frappe = None


@unittest.skipIf(_real_frappe is not None, "isolated source-only value API stubs")
class ValueApiPermissionTests(unittest.TestCase):
	def setUp(self):
		self.names = (
			"frappe",
			"datavault.api.values",
			"datavault.database",
			"datavault.api.security",
			"datavault.api.transactions",
			"datavault.native_values",
		)
		self.old_modules = {name: sys.modules.get(name) for name in self.names}
		for name in self.names:
			sys.modules.pop(name, None)
		self.readable = True

		frappe = types.ModuleType("frappe")
		frappe.ValidationError = type("ValidationError", (Exception,), {})
		frappe.PermissionError = type("PermissionError", (Exception,), {})
		frappe.session = types.SimpleNamespace(user="test@example.com")
		frappe.whitelist = lambda *args, **kwargs: (lambda function: function)
		frappe.has_permission = lambda *args, **kwargs: True
		frappe.get_list = lambda *args, **kwargs: []
		self.stored = "secret"
		frappe.db = types.SimpleNamespace(db_type="mariadb", get_value=lambda *args, **kwargs: self.stored)

		def throw(message, exception=frappe.ValidationError, *args, **kwargs):
			raise exception(message)

		frappe.throw = throw
		sys.modules["frappe"] = frappe
		self.frappe = frappe

		security = types.ModuleType("datavault.api.security")
		security.require_authentication = lambda: "test@example.com"
		security.has_permission = lambda *args, **kwargs: True
		security.require_permission = lambda *args, **kwargs: None
		security.column_name = security.table_name = lambda name: f"`{name}`"
		sys.modules["datavault.api.security"] = security

		native_values = types.ModuleType("datavault.native_values")
		native_values.can_read_value = lambda fieldname: self.readable
		sys.modules["datavault.native_values"] = native_values
		self.values = importlib.import_module("datavault.api.values")

	def tearDown(self):
		for name in self.names:
			sys.modules.pop(name, None)
		for name, module in self.old_modules.items():
			if module is not None:
				sys.modules[name] = module

	def test_serialization_never_returns_an_unreadable_plaintext_value(self):
		self.readable = False
		result = self.values._serialize(
			"password", {"name": "PASS-1", "password": "  secret  "}, return_value=True
		)
		self.assertIsNone(result["value"])
		self.assertNotIn("secret", str(result))

	def test_raw_value_lookup_fails_closed_before_querying(self):
		self.readable = False
		self.frappe.get_list = lambda *args, **kwargs: self.fail("unauthorized query")
		with self.assertRaises(self.frappe.PermissionError):
			self.values._find_by_value("password", "secret")

	def test_link_only_lookup_does_not_require_value_projection(self):
		self.readable = False
		calls = []

		def get_list(doctype, fields=None, **kwargs):
			calls.append(fields)
			return [{"name": "PASS-1"}]

		self.frappe.get_list = get_list
		row = self.values._find_by_name("password", "PASS-1", include_value=False)
		self.assertEqual(row["name"], "PASS-1")
		self.assertEqual(calls, [["name"]])

	def test_public_name_only_raw_lookup_still_fails_closed(self):
		self.readable = False
		self.frappe.get_list = lambda *args, **kwargs: self.fail("unauthorized query")
		with self.assertRaises(self.frappe.PermissionError):
			self.values.lookup_value("password", "secret", return_value=False)

	def test_internal_link_lookup_does_not_expose_or_require_value_projection(self):
		self.readable = False
		calls = []

		def get_list(doctype, fields=None, **kwargs):
			calls.append(fields)
			return [{"name": "PASS-1"}]

		self.frappe.get_list = get_list
		row = self.values.lookup_value_for_entry("password", "secret")
		self.assertEqual(row, {"name": "PASS-1"})
		self.assertEqual(calls, [["name"]])
		self.assertNotIn("secret", str(row))

	def test_internal_raw_entry_lookup_remains_name_only(self):
		self.readable = False
		calls = []

		def get_list(doctype, fields=None, **kwargs):
			calls.append(fields)
			return [{"name": "PASS-1"}]

		self.frappe.get_list = get_list
		row = self.values.resolve_value_for_entry("Password Datavault", "secret", allow_create=False)
		self.assertEqual(row["name"], "PASS-1")
		self.assertNotIn("value", row)
		self.assertEqual(calls, [["name"]])

	def test_collation_variant_is_never_linked_as_the_requested_value(self):
		self.frappe.get_list = lambda *args, **kwargs: [{"name": "VALUE-1"}]
		for fieldname, stored, requested in (
			("password", "hunter2", "Hunter2"),
			("password", "secret", "secret "),
			("password", "cafe", "café"),
			("username", "alice", "Alice"),
			("url_name", "https://example.test/a", "https://example.test/A"),
			("email_address", "jose@example.test", "josé@example.test"),
		):
			with self.subTest(fieldname=fieldname, requested=requested):
				self.stored = stored
				with self.assertRaises(self.frappe.ValidationError) as raised:
					self.values.resolve_value_for_entry(fieldname, requested)
				self.assertNotIn(stored, str(raised.exception))
				self.assertNotIn(requested, str(raised.exception))
				# A read-only lookup simply has no exact match.
				self.assertIsNone(self.values.lookup_value(fieldname, requested, return_value=False))

	def test_case_insensitive_identifiers_are_still_reused(self):
		self.frappe.get_list = lambda *args, **kwargs: [{"name": "VALUE-1"}]
		for fieldname, stored, requested in (
			("email_address", "User@Example.test", "user@example.test"),
			("domain_name", "Example.test", "example.TEST"),
			("ipv4_or_ipv6", "fe80::1", "FE80::1"),
		):
			with self.subTest(fieldname=fieldname):
				self.stored = stored
				row = self.values.resolve_value_for_entry(fieldname, requested)
				self.assertEqual(row["name"], "VALUE-1")

	def test_metadata_reports_field_level_read_access(self):
		self.readable = False
		metadata = self.values.get_value_metadata("password")
		self.assertFalse(metadata[0]["can_read"])


if __name__ == "__main__":
	unittest.main()
