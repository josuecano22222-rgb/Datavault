"""Source-only regression tests for Entry raw-value versus Link saves."""

from __future__ import annotations

import importlib
import sys
import types
import unittest
from unittest.mock import patch

from datavault.datavault_config import VALUE_GRANT_KEY, VALUE_GRANT_TTL_SECONDS

try:
	import frappe as _real_frappe
except ImportError:
	_real_frappe = None


_CONTROLLER = "datavault.datavault.doctype.datavault_entry.datavault_entry"
_RESOLUTION = "datavault.api.resolution"


class _Document:
	"""Small Document boundary used by the isolated controller tests."""

	def __init__(self):
		self.values = {}
		self.db_values = {}
		self.new = True
		self.flags = {}
		self.name = None

	def get(self, key, default=None):
		return self.values.get(key, default)

	def set(self, key, value):
		self.values[key] = value

	def is_new(self):
		return self.new

	def get_db_value(self, key):
		return self.db_values.get(key)

	def _validate_links(self):
		# Record what the native validator would have received.
		self.native_link_values = dict(self.values)


@unittest.skipIf(_real_frappe is not None, "isolated source-only Entry controller tests")
class EntrySaveTests(unittest.TestCase):
	def setUp(self):
		self.names = {"USER-1", "PASS-OPAQUE", "PASS-NEW", "PRIVATE-1", "LEGACY-NAME"}
		self.resolved = []
		self.permission_checks = []
		self.old_modules = {}
		for name in (
			"frappe",
			"frappe.model",
			"frappe.model.document",
			"datavault.api.values",
			"datavault.api.resolution",
			"datavault.api.transactions",
			_CONTROLLER,
		):
			self.old_modules[name] = sys.modules.get(name)

		frappe = types.ModuleType("frappe")
		frappe.ValidationError = type("ValidationError", (Exception,), {})
		frappe.PermissionError = type("PermissionError", (Exception,), {})
		frappe.QueryDeadlockError = type("QueryDeadlockError", (Exception,), {})
		frappe.flags = {}
		frappe.session = types.SimpleNamespace(user="test@example.com")

		def throw(message, exception=frappe.ValidationError, *args, **kwargs):
			raise exception(message)

		frappe.throw = throw
		frappe.has_permission = self.has_permission
		frappe.generate_hash = lambda length=32: f"grant-{len(self.cache.data) + 1}"
		self.cache = types.SimpleNamespace(data={})
		self.cache.set_value = lambda key, value, **kwargs: self.cache.data.__setitem__(key, value)
		self.cache.get_value = lambda key, **kwargs: self.cache.data.get(key)
		frappe.cache = lambda: self.cache
		frappe.db = types.SimpleNamespace(
			exists=self.exists,
			savepoint=lambda name: None,
			release_savepoint=lambda name: None,
			rollback=lambda **kwargs: None,
		)
		sys.modules["frappe"] = frappe
		model = types.ModuleType("frappe.model")
		model.__path__ = []
		document = types.ModuleType("frappe.model.document")
		document.Document = _Document
		sys.modules["frappe.model"] = model
		sys.modules["frappe.model.document"] = document

		values = types.ModuleType("datavault.api.values")
		values.resolve_value_for_entry = self.resolve_value
		sys.modules["datavault.api.values"] = values
		sys.modules.pop(_RESOLUTION, None)
		sys.modules.pop("datavault.api.transactions", None)
		sys.modules.pop(_CONTROLLER, None)
		self.resolution = importlib.import_module(_RESOLUTION)
		self.controller = importlib.import_module(_CONTROLLER)

	def tearDown(self):
		for name, module in self.old_modules.items():
			if module is None:
				sys.modules.pop(name, None)
			else:
				sys.modules[name] = module

	def exists(self, doctype, name):
		return name in self.names

	def has_permission(self, doctype, ptype=None, doc=None):
		self.permission_checks.append((doctype, ptype, doc))
		return doc != "PRIVATE-1"

	def resolve_value(self, doctype, value, **kwargs):
		self.resolved.append((doctype, value, kwargs))
		name = "PASS-NEW" if doctype == "Password Datavault" else f"RESOLVED-{value}"
		self.names.add(name)
		return {"name": name}

	def entry(self, **values):
		doc = self.controller.DatavaultEntry()
		doc.values = {
			"type": "USERNAME_PASSWORD",
			"username": "USER-1",
			"password": "PASS-OPAQUE",
			**values,
		}
		doc.db_values = {"username": "USER-1", "password": "PASS-OPAQUE"}
		doc.new = False
		doc.name = "DER-0001"
		return doc

	def grant(self, fieldname, link, entry_name="DER-0001"):
		return self.resolution.issue_grant(fieldname, link, entry_name=entry_name)

	def test_raw_password_matching_existing_name_uses_raw_resolution(self):
		doc = self.entry(password="PASS-OPAQUE")
		doc.db_values["password"] = "PASS-OLD"
		doc.validate()
		self.assertEqual(doc.get("password"), "PASS-NEW")
		self.assertEqual(self.resolved[-1][1], "PASS-OPAQUE")
		self.assertFalse(self.resolved[-1][2]["allow_link_name"])

	def test_changed_password_without_marker_is_not_assumed_to_be_a_link(self):
		doc = self.entry(password="raw-password")
		doc.validate()
		self.assertEqual(doc.get("password"), "PASS-NEW")
		self.assertEqual(self.resolved[-1][1], "raw-password")

	def test_new_entry_never_stores_a_password_record_id_as_text(self):
		# ``frappe.copy_doc`` produces exactly this document.
		doc = self.entry(password="PASS-OPAQUE")
		doc.new = True
		with self.assertRaises(self.controller.frappe.ValidationError):
			doc.validate()
		self.assertNotIn("PASS-OPAQUE", [value for _doctype, value, _options in self.resolved])

	def test_restored_entry_keeps_its_links(self):
		doc = self.entry()
		doc.new = True
		doc.flags = {"from_restore": True}
		doc.validate()
		self.assertEqual(doc.get("password"), "PASS-OPAQUE")
		self.assertEqual(self.resolved, [])

	def test_forged_legacy_mode_key_does_not_select_a_link(self):
		doc = self.entry(
			password="PASS-OPAQUE",
			__datavault_value_modes={"password": "link"},
		)
		doc.db_values["password"] = "PASS-OLD"
		doc.validate()
		self.assertEqual(doc.get("password"), "PASS-NEW")
		self.assertEqual(self.resolved[-1][1], "PASS-OPAQUE")

	def test_raw_non_password_name_collision_uses_raw_resolution(self):
		doc = self.entry(username="LEGACY-NAME")
		doc.validate()
		self.assertEqual(doc.get("username"), "RESOLVED-LEGACY-NAME")
		self.assertEqual(self.resolved[-1][1], "LEGACY-NAME")
		self.assertFalse(self.resolved[-1][2]["allow_link_name"])

	def test_server_issued_link_grant_is_accepted(self):
		token = self.grant("password", "PASS-OPAQUE")
		doc = self.entry(**{VALUE_GRANT_KEY: {"password": token}})
		doc.validate()
		self.assertEqual(doc.get("password"), "PASS-OPAQUE")
		self.assertEqual(self.resolved, [])
		self.assertIn(("Password Datavault", "read", "PASS-OPAQUE"), self.permission_checks)

	def test_forged_grant_is_denied(self):
		doc = self.entry(**{VALUE_GRANT_KEY: {"password": "forged"}})
		with self.assertRaises(self.controller.frappe.ValidationError):
			doc.validate()
		self.assertEqual(self.resolved, [])

	def test_unauthorized_granted_link_is_denied(self):
		token = self.grant("password", "PRIVATE-1")
		doc = self.entry(password="PRIVATE-1", **{VALUE_GRANT_KEY: {"password": token}})
		with self.assertRaises(self.controller.frappe.PermissionError):
			doc.validate()
		self.assertEqual(self.resolved, [])

	def test_grant_expiry_is_enforced_by_issued_at(self):
		token = self.grant("password", "PASS-OPAQUE")
		record = next(iter(self.cache.data.values()))
		doc = self.entry(password="PASS-OPAQUE", **{VALUE_GRANT_KEY: {"password": token}})
		with patch.object(
			self.resolution.time,
			"time",
			return_value=record["issued_at"] + VALUE_GRANT_TTL_SECONDS + 1,
		):
			with self.assertRaises(self.controller.frappe.ValidationError):
				doc.validate()
		self.assertEqual(self.resolved, [])

	def test_grant_is_bound_to_entry_field_and_value(self):
		token = self.grant("password", "PASS-OPAQUE")
		doc = self.entry(password="PASS-OPAQUE", **{VALUE_GRANT_KEY: {"username": token}})
		with self.assertRaises(self.controller.frappe.ValidationError):
			doc.validate()
		doc = self.entry(password="DIFFERENT", **{VALUE_GRANT_KEY: {"password": token}})
		with self.assertRaises(self.controller.frappe.ValidationError):
			doc.validate()
		doc = self.entry(password="PASS-OPAQUE", **{VALUE_GRANT_KEY: {"password": token}})
		doc.name = "DER-OTHER"
		with self.assertRaises(self.controller.frappe.ValidationError):
			doc.validate()

	def test_api_resolution_trust_ends_after_document_mutation(self):
		doc = self.entry(password="PASS-OPAQUE")
		self.resolution.mark_api_resolved(doc)
		self.assertTrue(self.resolution.api_resolved(doc))
		doc.set("password", "raw-password")
		self.assertFalse(self.resolution.api_resolved(doc))

	def test_native_link_validation_runs_after_raw_resolution(self):
		doc = self.entry(password="raw-password")
		doc._validate_links()
		self.assertEqual(doc.native_link_values["password"], "PASS-NEW")
		self.assertEqual(self.resolved[-1][1], "raw-password")


if __name__ == "__main__":
	unittest.main()
