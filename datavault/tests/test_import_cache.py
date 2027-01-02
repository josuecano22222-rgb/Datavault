"""The lookup cache a bulk import works under: what it may remember, and what it must not.

The rules that matter are the two that keep it honest — a miss is never remembered, and a remembered
failure is retracted by the next write — plus the one that keeps it harmless: no cache exists outside
an import, so a Desk page can never read an answer that belongs to somebody's running import.
"""

from __future__ import annotations

import importlib
import sys
import threading
import types
import unittest

from datavault import import_cache
from datavault.import_cache import LookupCache


class LookupCacheTests(unittest.TestCase):
	def test_a_remembered_link_is_answered_and_counted(self):
		cache = LookupCache()
		cache.remember_link(("email_address", "user@example.test", True), "EMAIL-0001")
		self.assertEqual(cache.link(("email_address", "user@example.test", True)), "EMAIL-0001")
		self.assertEqual(cache.stats()["hits"], 1)

	def test_a_miss_is_never_remembered(self):
		cache = LookupCache()
		self.assertIsNone(cache.link(("password", "secret", True)))
		self.assertIsNone(cache.link(("password", "secret", True)))
		self.assertEqual(cache.stats()["hits"], 0, "another lane may be creating that value right now")
		self.assertEqual(cache.stats()["misses"], 2)

	def test_an_empty_name_is_not_a_hit(self):
		cache = LookupCache()
		cache.remember_link(("password", "secret", True), None)
		self.assertIsNone(cache.link(("password", "secret", True)))

	def test_the_cache_has_a_ceiling(self):
		cache = LookupCache(limit=40)
		for index in range(200):
			cache.remember_link(("username", f"user-{index}", True), f"USER-{index}")
		self.assertLessEqual(len(cache._links), 40)
		self.assertTrue(cache.link(("username", "user-199", True)), "the newest answer survives")

	def test_a_failure_is_remembered_until_a_write_retracts_it(self):
		cache = LookupCache()
		key = ("target", ("username",), ("user",), False)
		cache.remember_failure(key, "Several entries match this row; add the ID of the right one")
		self.assertIn("Several entries", cache.failure(key))
		cache.forget_failures()
		self.assertIsNone(cache.failure(key), "a write may have made the row matchable")
		self.assertEqual(cache.stats()["retracted"], 1)


class ActivationTests(unittest.TestCase):
	def test_no_cache_exists_outside_an_import(self):
		self.assertIsNone(import_cache.current())

	def test_a_block_opens_and_closes_the_cache(self):
		with import_cache.activated() as cache:
			self.assertIs(import_cache.current(), cache)
		self.assertIsNone(import_cache.current())

	def test_the_cache_closes_even_when_the_import_raises(self):
		with self.assertRaises(RuntimeError):
			with import_cache.activated():
				raise RuntimeError("import failed")
		self.assertIsNone(import_cache.current())

	def test_a_nested_block_restores_the_outer_cache(self):
		with import_cache.activated() as outer:
			with import_cache.activated() as inner:
				self.assertIsNot(outer, inner)
				self.assertIs(import_cache.current(), inner)
			self.assertIs(import_cache.current(), outer)

	def test_lanes_do_not_share_a_cache(self):
		seen = {}

		def lane():
			seen["outside"] = import_cache.current()
			with import_cache.activated() as cache:
				cache.remember_link(("password", "secret", True), "PASS-1")
				seen["inside"] = cache.link(("password", "secret", True))

		with import_cache.activated() as main:
			thread = threading.Thread(target=lane)
			thread.start()
			thread.join()
			self.assertIsNone(main.link(("password", "secret", True)), "a lane's answers stay its own")
		self.assertIsNone(seen["outside"])
		self.assertEqual(seen["inside"], "PASS-1")


try:
	import frappe as _real_frappe
except ImportError:
	_real_frappe = None


@unittest.skipIf(_real_frappe is not None, "isolated source-only value lookup stubs")
class ValueLookupCachingTests(unittest.TestCase):
	"""The value lookup an import repeats is answered from the lane's cache, and only then."""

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

		frappe = types.ModuleType("frappe")
		frappe.ValidationError = type("ValidationError", (Exception,), {})
		frappe.PermissionError = type("PermissionError", (Exception,), {})
		frappe.session = types.SimpleNamespace(user="test@example.com")
		frappe.whitelist = lambda *args, **kwargs: (lambda function: function)
		frappe.has_permission = lambda *args, **kwargs: True
		frappe.get_list = lambda *args, **kwargs: []
		frappe.get_all = lambda *args, **kwargs: []
		frappe.db = types.SimpleNamespace(db_type="mariadb", get_value=lambda *args, **kwargs: "secret")
		frappe.throw = lambda message, exception=frappe.ValidationError, *a, **k: (_ for _ in ()).throw(
			exception(message)
		)
		sys.modules["frappe"] = frappe
		self.frappe = frappe

		security = types.ModuleType("datavault.api.security")
		security.require_authentication = lambda: "test@example.com"
		security.has_permission = lambda *args, **kwargs: True
		security.require_permission = lambda *args, **kwargs: None
		security.column_name = security.table_name = lambda name: f"`{name}`"
		sys.modules["datavault.api.security"] = security

		native_values = types.ModuleType("datavault.native_values")
		native_values.can_read_value = lambda fieldname: True
		sys.modules["datavault.native_values"] = native_values

		self.queries = []

		def get_list(doctype, fields=None, **kwargs):
			self.queries.append((doctype, fields))
			return [{"name": "PASS-0001"}]

		self.frappe.get_list = get_list
		self.values = importlib.import_module("datavault.api.values")

	def tearDown(self):
		for name in self.names:
			sys.modules.pop(name, None)
		for name, module in self.old_modules.items():
			if module is not None:
				sys.modules[name] = module

	def test_the_same_value_is_looked_up_once_per_lane(self):
		with import_cache.activated() as cache:
			for _row in range(500):
				found = self.values.lookup_import_link("password", "secret")
				self.assertEqual(found, "PASS-0001")
			self.assertEqual(len(self.queries), 1, "499 of 500 rows were answered from memory")
			self.assertEqual(cache.stats()["hits"], 499)

	def test_without_an_import_every_row_still_reads_the_database(self):
		for _row in range(5):
			self.values.lookup_import_link("password", "secret")
		self.assertEqual(len(self.queries), 5, "the Desk keeps reading the truth")

	def _prefetchable(self, stored: dict[str, str]):
		"""A stub database that answers one ``IN (…)`` with the records it holds."""

		def get_list(doctype, fields=None, filters=None, **kwargs):
			self.queries.append((doctype, fields))
			wanted = filters[0][2] if isinstance(filters, list) and filters else []
			return [
				{"name": f"PASS-{index}", "password": value}
				for index, value in enumerate(wanted)
				if value in stored
			]

		self.frappe.get_list = get_list

	def test_a_batch_of_values_costs_one_query_instead_of_one_each(self):
		values = [f"secret-{index}" for index in range(200)]
		self._prefetchable({value: value for value in values})
		with import_cache.activated() as cache:
			asked = self.values.prefetch_import_links({"password": values})
			self.assertEqual(asked, 1, "one IN (…) answers two hundred values")
			self.assertEqual(len(self.queries), 1)
			# Every later per-row lookup is answered from what the batch already learned.
			for value in values:
				self.assertIsNotNone(self.values.lookup_import_link("password", value))
			self.assertEqual(len(self.queries), 1, "the per-row lookups never reached the database")
			self.assertEqual(cache.stats()["hits"], 200)

	def test_a_prefetch_is_skipped_without_an_import(self):
		self._prefetchable({"secret": "secret"})
		self.assertEqual(self.values.prefetch_import_links({"password": ["secret"]}), 0)
		self.assertEqual(self.queries, [])

	def test_a_prefetch_does_not_remember_an_ambiguous_value(self):
		# A collation that matches one stored value twice must be left to the per-row lookup,
		# which knows how to report it; the prefetch only warms what is unambiguous.
		def get_list(doctype, fields=None, filters=None, **kwargs):
			self.queries.append((doctype, fields))
			return [
				{"name": "PASS-0001", "password": "secret"},
				{"name": "PASS-0002", "password": "secret"},
			]

		self.frappe.get_list = get_list
		with import_cache.activated() as cache:
			self.values.prefetch_import_links({"password": ["secret"]})
			self.assertEqual(cache.stats()["links"], 0)
			# The row's own lookup still asks, and still reports the ambiguity it finds.
			with self.assertRaises(self.frappe.ValidationError):
				self.values.lookup_import_link("password", "secret")
		self.assertEqual(len(self.queries), 2, "the prefetch decided nothing on its own")

	def test_a_prefetch_ignores_a_value_it_cannot_normalise(self):
		self._prefetchable({"secret": "secret"})
		with import_cache.activated():
			self.values.prefetch_import_links({"password": ["", "secret"], "not_a_field": ["x"]})
		self.assertEqual(len(self.queries), 1)

	def test_a_value_that_does_not_exist_is_not_remembered(self):
		self.frappe.get_list = lambda doctype, fields=None, **kwargs: []
		with import_cache.activated():
			for _row in range(3):
				self.assertIsNone(self.values.lookup_import_link("password", "unknown"))
		self.assertIsNone(import_cache.current())


if __name__ == "__main__":
	unittest.main()
