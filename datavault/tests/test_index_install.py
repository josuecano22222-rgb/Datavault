"""Creating the search indexes must never be able to abort a migrate.

`ensure_search_indexes` runs from `after_install` and `after_migrate`. A hosted database whose
user may not run DDL therefore used to make `bench migrate` fail on a site that had nothing wrong
with it. It now reports each statement it could not run, logs the database's own error, and
returns — with `strict=True` kept for the CI database jobs that do have DDL rights.
"""

from __future__ import annotations

import contextlib
import importlib
import io
import sys
import types
import unittest


class FakePostgres:
	db_type = "postgres"
	db_schema = "public"

	def __init__(self, existing=(), ddl_error=None, trigram="public"):
		self.existing = set(existing)
		self.ddl_error = ddl_error
		self.trigram = trigram
		self.ddl = []
		self.commits = 0
		self.rollbacks = 0

	def sql(self, query, *args, **kwargs):
		if "pg_extension" in query:
			return [(self.trigram,)] if self.trigram else []
		if "pg_index" in query:
			return [(name,) for name in self.existing]
		return []

	def sql_ddl(self, statement):
		if self.ddl_error:
			raise RuntimeError(self.ddl_error)
		self.ddl.append(statement)

	def commit(self):
		self.commits += 1

	def rollback(self):
		self.rollbacks += 1


class IndexInstallTests(unittest.TestCase):
	def setUp(self):
		self.saved = dict(sys.modules)
		self.logged = []

	def tearDown(self):
		sys.modules.clear()
		sys.modules.update(self.saved)

	def load(self, db):
		for name in [name for name in sys.modules if name.startswith("datavault")]:
			del sys.modules[name]
		frappe = types.ModuleType("frappe")
		frappe.db = db
		frappe._ = lambda message: message
		frappe.log_error = lambda **kwargs: self.logged.append(kwargs)
		sys.modules["frappe"] = frappe
		return importlib.import_module("datavault.search.indexes")

	def run_quietly(self, function, *args, **kwargs):
		out = io.StringIO()
		with contextlib.redirect_stdout(out):
			result = function(*args, **kwargs)
		return result, out.getvalue()

	def test_a_user_without_ddl_rights_gets_statements_not_an_exception(self):
		db = FakePostgres(ddl_error="permission denied for schema public")
		indexes = self.load(db)
		report, output = self.run_quietly(indexes.ensure_search_indexes)
		self.assertEqual(report["created"], [])
		self.assertTrue(report["failed"])
		self.assertEqual(len(report["statements"]), len(report["failed"]), "one statement per failed index")
		self.assertIn("search indexes could not be created", output)
		self.assertIn("CREATE INDEX", output)
		self.assertIn("permission denied", self.logged[0]["message"])
		self.assertEqual(len(self.logged), len(report["failed"]), "one log per failed index")

	def test_strict_re_raises_for_the_database_jobs(self):
		db = FakePostgres(ddl_error="permission denied for schema public")
		indexes = self.load(db)
		with self.assertRaises(RuntimeError):
			indexes.ensure_search_indexes(strict=True)

	def test_a_database_that_allows_ddl_creates_them_and_commits_each_one(self):
		db = FakePostgres()
		indexes = self.load(db)
		report, _output = self.run_quietly(indexes.ensure_search_indexes)
		self.assertEqual(report["failed"], [])
		self.assertEqual(report["created"], list(report["created"]))
		self.assertTrue(report["created"])
		created = [statement for statement in db.ddl if statement.startswith("CREATE INDEX")]
		self.assertEqual(len(created), len(report["created"]))
		self.assertGreaterEqual(db.commits, len(report["created"]), "one commit per index")

	def test_a_present_index_is_not_created_again(self):
		# The first run's names, replayed as already-present: nothing is issued.
		first = FakePostgres()
		names = list(self.run_quietly(self.load(first).ensure_search_indexes)[0]["created"])
		second = FakePostgres(existing=names)
		report, _output = self.run_quietly(self.load(second).ensure_search_indexes)
		self.assertEqual(report["created"], [])
		self.assertEqual(second.ddl, [])

	def test_the_report_answers_without_creating_anything(self):
		db = FakePostgres()
		report = self.load(db).search_index_report()
		self.assertEqual(db.ddl, [], "a diagnostic must not change the site it inspects")
		self.assertTrue(report["missing"])
		self.assertTrue(report["postgres"])

	def test_pg_trgm_absence_is_one_message_and_a_partial_report(self):
		db = FakePostgres(trigram=None)
		indexes = self.load(db)
		report, output = self.run_quietly(indexes.ensure_search_indexes)
		self.assertFalse(report["partial_search_indexed"])
		self.assertIn("pg_trgm", output)
		self.assertNotIn("gin_trgm_ops", " ".join(db.ddl))

	def test_the_reason_pg_trgm_is_missing_is_logged(self):
		db = FakePostgres(trigram=None)
		db.sql_ddl = lambda statement: (_ for _ in ()).throw(RuntimeError("must be superuser"))
		indexes = self.load(db)
		self.run_quietly(indexes.ensure_search_indexes)
		titles = [entry["title"] for entry in self.logged]
		self.assertIn("Datavault: pg_trgm could not be enabled", titles)
		self.assertIn("must be superuser", " ".join(entry["message"] for entry in self.logged))


if __name__ == "__main__":
	unittest.main()
