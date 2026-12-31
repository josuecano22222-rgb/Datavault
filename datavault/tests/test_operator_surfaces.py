"""Bench-free regressions for the operator surface: health report, privacy switch, tasks, CLI."""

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

_APP_MODULES = (
	"datavault.api.permission",
	"datavault.api.health",
	"datavault.api.security",
	"datavault.privacy",
	"datavault.tasks",
	"datavault.maintenance",
	"datavault.database",
	"datavault.checks",
	"datavault.datavault_config",
	"datavault.translation",
)


class _Config:
	"""`frappe.conf` answers a missing key with a default, like the real one."""

	def __init__(self, **values):
		self.__dict__.update(values)

	def get(self, key, default=None):
		return self.__dict__.get(key, default)


class _Database:
	def __init__(self, counts=None, global_search=None):
		self.db_type = "mariadb"
		self.counts = counts or {}
		self.global_search = global_search or {}
		self.written = []

	def count(self, doctype, *args, **kwargs):
		if doctype not in self.counts:
			raise RuntimeError(f"no table for {doctype}")
		return self.counts[doctype]

	def get_value(self, doctype, name, fieldname, *args, **kwargs):
		return self.global_search.get(name)

	def set_value(self, doctype, name, fieldname, value, *args, **kwargs):
		self.written.append((name, fieldname, value))
		self.global_search[name] = value


@unittest.skipIf(_real_frappe is not None, "isolated source-only operator stubs")
class OperatorSurfaceTests(unittest.TestCase):
	def setUp(self):
		self.old_modules = {
			name: module
			for name, module in sys.modules.items()
			if name == "frappe" or name.startswith("frappe.") or name in _APP_MODULES
		}
		for name in list(sys.modules):
			if name == "frappe" or name.startswith("frappe.") or name in _APP_MODULES:
				sys.modules.pop(name, None if name not in self.old_modules else name)

		frappe = types.ModuleType("frappe")
		frappe.__path__ = []
		frappe.ValidationError = type("ValidationError", (Exception,), {})
		frappe.PermissionError = type("PermissionError", (Exception,), {})
		frappe.local = types.SimpleNamespace(site="test_site")
		frappe.session = types.SimpleNamespace(user="test@example.com")
		frappe.conf = _Config(db_type="mariadb")
		self.db = frappe.db = _Database()
		frappe.has_permission = lambda *args, **kwargs: True
		frappe.get_app_path = lambda app, *parts: "/bench/apps/datavault/datavault"
		frappe.logger = lambda name=None: types.SimpleNamespace(info=self.log_messages.append)
		self.log_messages = []

		def whitelist(methods=None, **kwargs):
			def register(function):
				return function

			return register

		def throw(message, exception=frappe.ValidationError, *args, **kwargs):
			raise exception(message)

		frappe.whitelist = whitelist
		frappe.throw = throw
		sys.modules["frappe"] = frappe
		model = types.ModuleType("frappe.model")
		model.get_permitted_fields = lambda *args, **kwargs: []
		sys.modules["frappe.model"] = model
		utils = types.ModuleType("frappe.utils")
		utils.add_days = lambda value, days: value
		utils.cint = lambda value=0: int(value or 0)
		utils.now_datetime = lambda: "2026-12-27 00:00:00"
		frappe.utils = utils
		sys.modules["frappe.utils"] = utils
		self.frappe = frappe

		self.health = importlib.import_module("datavault.api.health")
		self.privacy = importlib.import_module("datavault.privacy")
		self.tasks = importlib.import_module("datavault.tasks")

	def tearDown(self):
		for name in list(sys.modules):
			if name == "frappe" or name.startswith("frappe.") or name in _APP_MODULES:
				sys.modules.pop(name, None)
		sys.modules.update(self.old_modules)

	# Health report

	def _install_site(self, missing=(), index_missing=(), catalogue=True):
		self.health.shipped_documents = lambda: [
			("Workspace", "Datavault Control Center"),
			("Page", "datavault-search"),
			("Page", "vault-health"),
		]
		self.health.missing_documents = lambda documents: list(missing)
		self.health.studio_report = lambda: {"apps": {}, "ok": True}
		self.health.index_report = lambda: {
			"postgres": False,
			"missing": list(index_missing),
			"total": 12,
			"partial_search_indexed": False,
		}
		self.health.translation_report = lambda: {"catalogue": "ar.csv", "present": catalogue}
		self.db.counts = {PRIMARY_DOCTYPE: 42}
		for config in VALUE_FIELDS.values():
			self.db.counts.setdefault(config[0], 7)

	def test_a_complete_site_reports_ok_with_counts(self):
		self._install_site()
		report = self.health.vault_health()
		self.assertTrue(report["ok"])
		self.assertEqual((report["documents"]["expected"], report["documents"]["missing"]), (3, []))
		self.assertEqual(report["counts"][PRIMARY_DOCTYPE], 42)
		self.assertEqual(report["site"], "test_site")
		self.assertEqual(report["engine"], "mariadb")

	def test_a_missing_surface_makes_the_report_incomplete(self):
		self._install_site(missing=[{"doctype": "Page", "name": "vault-health"}])
		self.assertFalse(self.health.vault_health()["ok"])

	def test_a_missing_index_makes_the_report_incomplete(self):
		self._install_site(index_missing=["dv_entry_username_search"])
		report = self.health.vault_health()
		self.assertFalse(report["ok"], "an index the search relies on is not cosmetic")
		self.assertEqual(report["indexes"]["missing"], ["dv_entry_username_search"])

	def test_a_missing_catalogue_makes_the_report_incomplete(self):
		self._install_site(catalogue=False)
		self.assertFalse(self.health.vault_health()["ok"])

	def test_a_doctype_with_no_table_is_reported_as_unknown_not_zero(self):
		self._install_site()
		self.db.counts = {PRIMARY_DOCTYPE: 5}
		report = self.health.vault_health()
		self.assertEqual(report["counts"][PRIMARY_DOCTYPE], 5)
		self.assertIsNone(report["counts"][next(iter(datavault_value_doctypes()))])

	def test_a_user_without_permission_is_refused(self):
		self._install_site()
		self.frappe.has_permission = lambda *args, **kwargs: False
		with self.assertRaises(self.frappe.PermissionError):
			self.health.vault_health()

	# Privacy posture

	def test_the_default_posture_leaves_global_search_alone(self):
		self.db.global_search = {doctype: 1 for doctype in self.privacy.covered_doctypes()}
		self.assertEqual(self.privacy.apply_global_search_posture(), {"hidden": False, "changed": []})
		self.assertEqual(self.db.written, [])

	def test_the_switch_hides_every_doc_type_that_stores_text(self):
		self.db.global_search = {doctype: 1 for doctype in self.privacy.covered_doctypes()}
		self.frappe.conf = _Config(db_type="mariadb", **{self.privacy.CONFIG_KEY: 1})
		report = self.privacy.apply_global_search_posture()
		self.assertTrue(report["hidden"])
		hidden = {entry["doctype"] for entry in report["changed"]}
		self.assertEqual(hidden, set(self.privacy.covered_doctypes()))
		self.assertIn(PRIMARY_DOCTYPE, hidden)
		self.assertTrue(all(value == 0 for _name, _field, value in self.db.written))

	def test_turning_the_switch_off_restores_the_default(self):
		self.db.global_search = {doctype: 0 for doctype in self.privacy.covered_doctypes()}
		report = self.privacy.apply_global_search_posture()
		self.assertFalse(report["hidden"])
		self.assertTrue(all(value == 1 for _name, _field, value in self.db.written))

	def test_a_second_migrate_writes_nothing(self):
		self.frappe.conf = _Config(db_type="mariadb", **{self.privacy.CONFIG_KEY: 1})
		self.db.global_search = {doctype: 0 for doctype in self.privacy.covered_doctypes()}
		self.assertEqual(self.privacy.apply_global_search_posture()["changed"], [])

	def test_a_doc_type_that_was_never_migrated_does_not_fail_the_switch(self):
		self.frappe.conf = _Config(db_type="mariadb", **{self.privacy.CONFIG_KEY: 1})

		def missing(*args, **kwargs):
			raise RuntimeError("no such column")

		self.db.get_value = missing
		self.assertEqual(self.privacy.apply_global_search_posture()["changed"], [])

	# Scheduled maintenance

	def test_no_scheduled_work_happens_until_the_site_asks(self):
		self.assertIsNone(self.tasks.daily_maintenance())
		self.assertEqual(self.log_messages, [])

	def test_level_one_reports_without_deleting(self):
		self.frappe.conf = _Config(db_type="mariadb", **{self.tasks.CONFIG_KEY: 1})
		self.tasks.delete_unused_values = lambda older_than_days, dry_run: {"dry_run": dry_run}
		self.tasks.purge_deleted_records = lambda older_than_days, dry_run: {"dry_run": dry_run}
		report = self.tasks.daily_maintenance()
		self.assertTrue(report["dry_run"])
		self.assertEqual(report["week"], "daily")
		self.assertEqual(len(self.log_messages), 1)

	def test_level_two_deletes(self):
		self.frappe.conf = _Config(db_type="mariadb", **{self.tasks.CONFIG_KEY: 2})
		self.tasks.delete_unused_values = lambda older_than_days, dry_run: {"dry_run": dry_run}
		self.tasks.purge_deleted_records = lambda older_than_days, dry_run: {"dry_run": dry_run}
		self.assertFalse(self.tasks.daily_maintenance()["dry_run"])

	def test_a_nonsense_level_is_treated_as_off(self):
		self.frappe.conf = _Config(db_type="mariadb", **{self.tasks.CONFIG_KEY: "yes please"})
		self.assertIsNone(self.tasks.daily_maintenance())


def datavault_value_doctypes():
	return {config[0] for config in VALUE_FIELDS.values()}


class CommandModuleTests(unittest.TestCase):
	"""`bench datavault …`: the wrapper is thin, but it must expose what the docs promise."""

	def setUp(self):
		try:
			import click  # noqa: F401
		except ImportError:
			self.skipTest("click is not installed here")
		self.old_frappe = sys.modules.get("frappe")
		self.old_commands = sys.modules.get("frappe.commands")
		self.old_module = sys.modules.pop("datavault.commands", None)
		if self.old_frappe is None:
			frappe = types.ModuleType("frappe")
			frappe.__path__ = []
			sys.modules["frappe"] = frappe
		if self.old_commands is None:
			commands = types.ModuleType("frappe.commands")
			commands.get_site = lambda context: "test_site"
			commands.pass_context = lambda function: function
			sys.modules["frappe.commands"] = commands
			sys.modules["frappe"].commands = commands
		self.module = importlib.import_module("datavault.commands")

	def tearDown(self):
		sys.modules.pop("datavault.commands", None)
		for name, module in (
			("frappe", self.old_frappe),
			("frappe.commands", self.old_commands),
		):
			if module is None:
				sys.modules.pop(name, None)
			else:
				sys.modules[name] = module
		if self.old_module is not None:
			sys.modules["datavault.commands"] = self.old_module

	def test_the_group_exposes_the_documented_commands(self):
		self.assertIsInstance(self.module.commands, list)
		group = self.module.commands[0]
		self.assertEqual(group.name, "datavault")
		self.assertEqual(set(group.commands), {"status", "cleanup", "purge"})

	def test_every_destructive_command_is_a_dry_run_without_apply(self):
		group = self.module.commands[0]
		for name in ("cleanup", "purge"):
			options = {param.name: param for param in group.commands[name].params}
			self.assertIn("apply_changes", options, f"{name} must not delete by default")
			self.assertTrue(options["apply_changes"].is_flag)
			self.assertIsNot(options["apply_changes"].default, True)


if __name__ == "__main__":
	unittest.main()
