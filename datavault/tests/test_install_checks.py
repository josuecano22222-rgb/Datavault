"""The install check: what an installed site should hold, and what it says when it does not.

`datavault.checks.verify_install` exists because two surfaces arrive with `bench migrate` rather
than with the code: the standard documents Desk reads and the Studio app. A site that skipped
that step looks installed — the app is in `apps.txt`, the Desk loads — and answers "No dashboard
named Datavault Overview" or 404 on `/vault`. These tests drive the check against a fake site so
each of those answers becomes a line an operator can read, and so the check itself keeps working
on a framework that has no Studio at all.
"""

from __future__ import annotations

import contextlib
import importlib
import io
import sys
import types
import unittest
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent.parent  # apps/datavault/datavault


class FakeDb:
	"""Enough of `frappe.db` to answer the check: existence, one field, and no DDL."""

	db_type = "mariadb"

	def __init__(self, names=None, routes=None, published=None, raise_for=()):
		self.names = {doctype: set(values) for doctype, values in (names or {}).items()}
		self.routes = {doctype: set(values) for doctype, values in (routes or {}).items()}
		self.published = published or {}
		self.raise_for = set(raise_for)

	def exists(self, doctype, name):
		if doctype in self.raise_for:
			raise RuntimeError(f"DocType {doctype} does not exist")
		if isinstance(name, dict):
			return name.get("route") in self.routes.get(doctype, set())
		return name in self.names.get(doctype, set())

	def get_value(self, doctype, name, fieldname, *args, **kwargs):
		if doctype in self.raise_for:
			raise RuntimeError(f"DocType {doctype} does not exist")
		return self.published.get(name)

	def sql(self, *args, **kwargs):
		return []

	def sql_ddl(self, statement):
		raise RuntimeError("this database user may not create indexes")

	def commit(self):
		pass

	def rollback(self):
		pass


def fake_frappe(db):
	module = types.ModuleType("frappe")
	module.db = db
	module.local = types.SimpleNamespace(site="audit.test")
	module.get_app_path = lambda app: str(PACKAGE)
	module.log_error = lambda **kwargs: None
	module.throw = lambda message, *args, **kwargs: (_ for _ in ()).throw(RuntimeError(message))
	module._ = lambda message: message
	module.as_json = lambda value, **kwargs: str(value)
	module.generate_hash = lambda length=8: "0" * length
	return module


class InstallCheckTests(unittest.TestCase):
	def setUp(self):
		self.saved = dict(sys.modules)
		self.purge()

	def purge(self):
		for name in [name for name in sys.modules if name.startswith("datavault")]:
			del sys.modules[name]
		sys.modules.pop("datavault.search.indexes", None)

	def tearDown(self):
		sys.modules.clear()
		sys.modules.update(self.saved)

	def load(self, db, indexes=None):
		"""Import a fresh `datavault.checks` bound to this fake site."""

		self.purge()
		sys.modules["frappe"] = fake_frappe(db)
		module = importlib.import_module("datavault.checks")
		indexes_module = types.ModuleType("datavault.search.indexes")
		indexes_module.search_index_report = indexes or (
			lambda: {"postgres": False, "missing": [], "total": 20, "partial_search_indexed": False}
		)
		sys.modules["datavault.search.indexes"] = indexes_module
		return module

	def shipped(self):
		"""The documents the app ships, read once from a probe load."""

		return self.load(FakeDb()).shipped_documents()

	def a_complete_site(self):
		"""A fake site that holds every surface the check expects."""

		names = {}
		for doctype, name in self.shipped():
			names.setdefault(doctype, set()).add(name)
		names["Studio Page"] = {"page-3f81c2a7", "page-9d4e0b15"}
		names["Studio App"] = {"vault"}
		return FakeDb(
			names=names,
			routes={"Studio App": {"vault"}},
			published={"page-3f81c2a7": 1, "page-9d4e0b15": 1},
		)

	def run_check(self, module):
		out = io.StringIO()
		with contextlib.redirect_stdout(out):
			report = module.verify_install()
		return report, out.getvalue()

	def _bundle_site(self, build: str | None):
		"""A fake app folder and a fake bench, so the answer cannot come from this checkout."""

		import tempfile

		module = self.load(FakeDb())
		root = Path(tempfile.mkdtemp())
		self.addCleanup(lambda: __import__("shutil").rmtree(root, ignore_errors=True))
		module.package = lambda: root / "apps" / "datavault" / "datavault"
		sys.modules["frappe"].utils = types.SimpleNamespace(get_bench_path=lambda: root / "bench")
		if build:
			manifest = root / build / "vault" / ".vite" / "manifest.json"
			manifest.parent.mkdir(parents=True)
			manifest.write_text("{}", encoding="utf-8")
		return module

	def test_a_bundle_synced_to_the_bench_assets_counts_as_built(self):
		"""`bench build` syncs the app's public folder into sites/assets, so ask both places.

		Asking only the app's own `public/app_builds/` told operators a working site was "not
		built" — the pages rendered from the synced copy the whole time.
		"""

		module = self._bundle_site("bench/sites/assets/datavault/app_builds")
		self.assertTrue(module.studio_bundle("vault")["built"])

	def test_the_apps_own_public_folder_also_counts(self):
		module = self._bundle_site("apps/datavault/datavault/public/app_builds")
		self.assertTrue(module.studio_bundle("vault")["built"])

	def test_a_bundle_that_exists_nowhere_is_reported_missing(self):
		module = self._bundle_site(None)
		self.assertFalse(module.studio_bundle("vault")["built"])

	def test_the_check_covers_every_surface_this_app_ships(self):
		counts = {}
		for doctype, _name in self.shipped():
			counts[doctype] = counts.get(doctype, 0) + 1
		self.assertEqual(counts["Number Card"], 6)
		self.assertEqual(counts["Dashboard Chart"], 4)
		self.assertEqual(counts["Dashboard"], 1)
		self.assertEqual(counts["Workspace"], 1)
		self.assertEqual(counts["Sidebar"], 1)
		self.assertEqual(counts["Dock"], 1)
		self.assertEqual(counts["Print Format"], 1)

	def test_a_complete_site_passes(self):
		module = self.load(self.a_complete_site())
		report, output = self.run_check(module)
		self.assertTrue(report["ok"], output)
		self.assertEqual(report["documents"]["missing"], [])
		self.assertTrue(report["studio"]["ok"])
		self.assertIn("standard documents: ", output)

	def test_a_site_without_a_card_names_the_card(self):
		complete = self.a_complete_site()
		complete.names["Number Card"].discard("URL Values")
		module = self.load(complete)
		report, output = self.run_check(module)
		self.assertFalse(report["ok"])
		self.assertIn({"doctype": "Number Card", "name": "URL Values"}, report["documents"]["missing"])
		self.assertIn("missing: Number Card URL Values", output)
		self.assertIn("Run bench migrate", output)

	def test_an_unpublished_studio_page_fails_the_studio_report(self):
		db = self.a_complete_site()
		db.published["page-9d4e0b15"] = 0
		module = self.load(db)
		report, output = self.run_check(module)
		self.assertFalse(report["studio"]["ok"])
		self.assertIn("unpublished", output)

	def test_a_site_without_the_home_page_says_so(self):
		db = self.a_complete_site()
		db.names["Studio Page"] = {"page-9d4e0b15"}
		module = self.load(db)
		report, output = self.run_check(module)
		self.assertFalse(report["studio"]["ok"])
		self.assertIn("the home page page-3f81c2a7 is missing on this site", output)
		self.assertEqual(
			[n for n in report["documents"]["missing"] if n["doctype"] == "Studio Page"],
			[],
			"a Studio page is not a standard-document fixture; the studio block reports it",
		)

	def test_a_framework_without_studio_is_reported_not_raised(self):
		module = self.load(FakeDb(raise_for={"Studio App", "Studio Page"}))
		report, output = self.run_check(module)
		self.assertFalse(report["studio"]["ok"])
		self.assertIn("Studio app vault (/vault): missing", output)

	def test_an_imported_but_unbuilt_studio_app_is_named(self):
		module = self.load(self.a_complete_site())
		# Whether this checkout has a built bundle depends on who built it, so the answer is set.
		module.studio_bundle = lambda name: {
			"built": False,
			"manifest": f"public/app_builds/{name}/.vite/manifest.json",
		}
		report, output = self.run_check(module)
		self.assertFalse(report["studio"]["apps"]["vault"]["built"])
		self.assertIn("not built: run bench build --app datavault", output)
		self.assertTrue(report["ok"], "an unbuilt bundle is a warning, not an incomplete install")

	def test_a_complete_site_keeps_the_migrate_output_quiet(self):
		module = self.load(self.a_complete_site())
		report, output = self.run_check(module)
		self.assertTrue(report["ok"])
		self.assertNotIn("missing part of the app", output)

	def test_an_incomplete_site_says_so_after_the_migrate(self):
		module = self.load(FakeDb())
		out = io.StringIO()
		with contextlib.redirect_stdout(out):
			module.report_after_migrate()
		self.assertIn("missing part of the app", out.getvalue())

	def test_an_index_report_that_fails_is_a_line_not_an_exception(self):
		def explode():
			raise RuntimeError("no table for Datavault Entry")

		module = self.load(FakeDb(), indexes=explode)
		report, output = self.run_check(module)
		self.assertFalse(report["ok"])
		self.assertIn("could not be inspected", output)
		self.assertIn("no table", report["indexes"]["error"])


if __name__ == "__main__":
	unittest.main()
