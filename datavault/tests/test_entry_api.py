"""Source-only regressions for Entry raw values, Links, and import scope."""

from __future__ import annotations

import importlib
import sys
import types
import unittest

try:
	import frappe as _real_frappe
except ImportError:
	_real_frappe = None


_ENTRIES = "datavault.api.entries"


@unittest.skipIf(_real_frappe is not None, "isolated source-only Entry API tests")
class EntryApiTests(unittest.TestCase):
	def setUp(self):
		self.module_names = (
			"frappe",
			_ENTRIES,
			"datavault.api.values",
			"datavault.api.security",
			"datavault.api.resolution",
			"datavault.native_values",
		)
		self.old_modules = {name: sys.modules.get(name) for name in self.module_names}
		self.resolved = []

		frappe = types.ModuleType("frappe")
		frappe.ValidationError = type("ValidationError", (Exception,), {})
		frappe.PermissionError = type("PermissionError", (Exception,), {})
		frappe.session = types.SimpleNamespace(user="test@example.com")
		frappe.flags = {}
		frappe.whitelist = lambda *args, **kwargs: (lambda function: function)

		def throw(message, exception=frappe.ValidationError, *args, **kwargs):
			raise exception(message)

		frappe.throw = throw
		frappe.has_permission = lambda *args, **kwargs: True
		sys.modules["frappe"] = frappe

		values = types.ModuleType("datavault.api.values")

		def resolve_value_for_entry(doctype, value, **kwargs):
			self.resolved.append((doctype, value, kwargs))
			return {"name": f"RESOLVED-{value}"}

		values.resolve_value_for_entry = resolve_value_for_entry
		values.lookup_value_for_entry = lambda *args, **kwargs: None
		values.lookup_import_link = lambda *args, **kwargs: None
		sys.modules["datavault.api.values"] = values

		security = types.ModuleType("datavault.api.security")
		security.require_authentication = lambda: "test@example.com"
		security.require_permission = lambda *args, **kwargs: None
		security.has_permission = lambda *args, **kwargs: True
		security.is_true = lambda value: bool(value)
		sys.modules["datavault.api.security"] = security

		resolution = types.ModuleType("datavault.api.resolution")
		resolution.mark_api_resolved = lambda doc: None
		sys.modules["datavault.api.resolution"] = resolution

		native_values = types.ModuleType("datavault.native_values")
		native_values.can_read_entry_value = lambda fieldname: True
		native_values.permitted_entry_fields = lambda fieldnames: tuple(fieldnames)
		native_values.resolve_link_values = lambda fieldname, names: {}
		sys.modules["datavault.native_values"] = native_values
		self.native_values = native_values
		sys.modules.pop(_ENTRIES, None)
		self.entries = importlib.import_module(_ENTRIES)

	def tearDown(self):
		for name, module in self.old_modules.items():
			if module is None:
				sys.modules.pop(name, None)
			else:
				sys.modules[name] = module

	def test_raw_value_and_explicit_link_cannot_overlap(self):
		with self.assertRaises(self.entries.frappe.ValidationError):
			self.entries._payload(
				{"type": "USERNAME_PASSWORD", "username": "raw-user"},
				links={"username": "LEGACY-NAME"},
			)

	def test_raw_values_and_explicit_links_are_accepted_separately(self):
		payload = self.entries._payload(
			{
				"type": "USERNAME_PASSWORD",
				"values": {"username": "raw-user"},
				"links": {"password": "PASS-OPAQUE"},
			}
		)
		self.assertEqual(payload["values"]["username"], "raw-user")
		self.assertEqual(payload["links"]["password"], "PASS-OPAQUE")

	def test_import_name_fallback_is_limited_to_non_password_cells(self):
		payload = self.entries._payload(
			{
				"type": "USERNAME_PASSWORD",
				"values": {"username": "LEGACY-NAME", "password": "PASS-OPAQUE"},
			}
		)
		self.entries._resolve_payload(payload, import_names=True)
		by_field = {doctype: kwargs for doctype, _, kwargs in self.resolved}
		self.assertTrue(by_field["Username Datavault"]["allow_link_name"])
		self.assertFalse(by_field["Password Datavault"]["allow_link_name"])

	def test_public_raw_resolution_keeps_name_fallback_disabled(self):
		payload = self.entries._payload(
			{
				"type": "USERNAME_PASSWORD",
				"values": {"username": "LEGACY-NAME", "password": "PASS-OPAQUE"},
			}
		)
		self.entries._resolve_payload(payload)
		self.assertTrue(self.resolved)
		self.assertTrue(all(not kwargs["allow_link_name"] for _, _, kwargs in self.resolved))

	def test_validate_entry_does_not_reveal_unreadable_values(self):
		looked_up = []

		def lookup(doctype, value):
			looked_up.append(doctype)

		self.entries.lookup_value_for_entry = lookup
		self.native_values.can_read_entry_value = lambda fieldname: fieldname != "password"
		result = self.entries.validate_entry(
			data={"type": "USERNAME_PASSWORD"}, values={"username": "raw-user", "password": "guess"}
		)
		self.assertEqual(looked_up, ["Username Datavault"])
		self.assertEqual(result["would_create"], ["username"])
		self.assertEqual(result["not_checked"], ["password"])

	def test_get_entry_checks_field_permission_before_loading_target_values(self):
		class Doc(dict):
			name = "DER-0001"

		doc = Doc(
			type="USERNAME_PASSWORD",
			naming_series="DER-.####",
			username="USER-1",
			password="PASS-1",
		)
		loaded = []

		def get_doc(doctype, name):
			loaded.append((doctype, name))
			self.assertEqual(doctype, "Datavault Entry")
			return doc

		self.entries.frappe.get_doc = get_doc
		self.native_values.can_read_entry_value = lambda fieldname: fieldname != "password"
		self.native_values.permitted_entry_fields = lambda fieldnames: tuple(
			fieldname for fieldname in fieldnames if fieldname != "naming_series"
		)

		def resolve_link_values(fieldname, names):
			self.assertEqual(fieldname, "username")
			self.assertEqual(list(names), ["USER-1"])
			return {"USER-1": "raw-user"}

		self.native_values.resolve_link_values = resolve_link_values
		result = self.entries.get_entry("DER-0001")
		self.assertEqual(result["username"], "raw-user")
		self.assertEqual(result["username_name"], "USER-1")
		self.assertIsNone(result["password"])
		self.assertTrue(result["password_unauthorized"])
		self.assertIsNone(result["naming_series"])
		self.assertTrue(result["naming_series_unauthorized"])
		self.assertEqual(loaded, [("Datavault Entry", "DER-0001")])


if __name__ == "__main__":
	unittest.main()
