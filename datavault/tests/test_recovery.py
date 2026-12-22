"""Concurrency, restore, and maintenance tests; these require a bench site.

The concurrent tests commit, because separate connections cannot see each other's
uncommitted rows. They remove what they created.
"""

import contextlib
import io
import threading
import unittest

try:
	import frappe
except ImportError:
	frappe = None

if frappe is not None:
	from frappe.core.doctype.deleted_document.deleted_document import restore
	from frappe.tests import IntegrationTestCase

	from datavault import maintenance
	from datavault.api.bulk import bulk_create_entries
	from datavault.api.entries import create_entry, get_entry
	from datavault.api.search import explain_search, global_search
	from datavault.api.values import find_or_create_value
	from datavault.datavault_config import PRIMARY_DOCTYPE, VALUE_FIELDS
else:
	IntegrationTestCase = unittest.TestCase

WORKERS = 6


@unittest.skipIf(frappe is None, "Frappe bench is not available")
class TestDatavaultRecovery(IntegrationTestCase):
	def setUp(self):
		self.suffix = frappe.generate_hash(length=8)

	def create(self, name="user", password="synthetic"):
		return create_entry(
			data={"type": "USERNAME_PASSWORD"},
			values={"username": f"{name}-{self.suffix}", "password": f"{password}-{self.suffix}"},
		)

	def deleted(self, doctype, name):
		return frappe.db.get_value("Deleted Document", {"deleted_doctype": doctype, "deleted_name": name})

	def restore(self, doctype, name):
		record = self.deleted(doctype, name)
		restore(record, alert=False)
		return frappe.db.get_value("Deleted Document", record, "new_name")

	def test_restored_entry_keeps_its_password(self):
		entry = self.create()
		frappe.delete_doc(PRIMARY_DOCTYPE, entry["name"])
		restored = get_entry(self.restore(PRIMARY_DOCTYPE, entry["name"]))
		self.assertEqual(restored["password"], entry["password"])
		self.assertEqual(restored["password_name"], entry["password_name"])

	def test_restore_after_the_password_was_deleted_too(self):
		entry = self.create()
		frappe.delete_doc(PRIMARY_DOCTYPE, entry["name"])
		frappe.delete_doc("Password Datavault", entry["password_name"])
		with self.assertRaises(frappe.ValidationError):
			self.restore(PRIMARY_DOCTYPE, entry["name"])
		name = self.restore("Password Datavault", entry["password_name"])
		self.assertEqual(name, entry["password_name"])
		restored = get_entry(self.restore(PRIMARY_DOCTYPE, entry["name"]))
		self.assertEqual(restored["password"], entry["password"])

	def test_copying_an_entry_in_code_never_stores_the_password_id(self):
		entry = self.create()
		with self.assertRaises(frappe.ValidationError):
			frappe.copy_doc(frappe.get_doc(PRIMARY_DOCTYPE, entry["name"])).insert()

	def test_values_that_cannot_be_names_are_stored(self):
		for value in (f"a<{self.suffix}", f"{self.suffix}>b", f"New Username Datavault {self.suffix}"):
			with self.subTest(value=value):
				created = find_or_create_value("Username Datavault", value)
				self.assertEqual(created["value"], value)
				self.assertEqual(find_or_create_value("Username Datavault", value)["name"], created["name"])

	def test_html_is_refused_instead_of_rewritten(self):
		with self.assertRaises(frappe.ValidationError):
			find_or_create_value("Username Datavault", f"<script>{self.suffix}</script>")
		password = f"<script>{self.suffix}</script>"
		self.assertEqual(find_or_create_value("Password Datavault", password)["value"], password)

	def test_search_ignores_case_except_where_the_database_keeps_it(self):
		entry = self.create(name="MixedCase")
		self.assertEqual(global_search(f"username:mixedcase-{self.suffix}")["total"], 1)
		self.assertEqual(global_search(entry["name"].lower(), mode="exact")["total"], 1)

	def test_search_ignores_case_in_a_renamed_entry_id(self):
		entry = self.create()
		name = f"ÉTÉ-{self.suffix}"
		frappe.rename_doc(PRIMARY_DOCTYPE, entry["name"], name)
		self.assertEqual(global_search(name.lower())["total"], 1)
		# An ASCII term also finds text next to other letters, whatever its case.
		self.assertEqual(global_search(f"-{self.suffix.upper()}", mode="suffix")["total"], 1)

	def test_changing_a_value_to_an_existing_one_is_refused(self):
		first, second = self.create(password="first"), self.create(name="other", password="second")
		doc = frappe.get_doc("Password Datavault", second["password_name"])
		doc.password = first["password"]
		with self.assertRaises(frappe.DuplicateEntryError):
			doc.save()
		doc.reload()
		doc.password = f"third-{self.suffix}"
		doc.save()
		self.assertEqual(get_entry(second["name"])["password"], doc.password)
		self.assertFalse(frappe.db.exists("Password Datavault", {"name": ["like", "reserve-%"]}))

	def test_search_does_not_wait_for_query_compilation(self):
		if frappe.db.db_type != "postgres":
			self.skipTest("Only PostgreSQL compiles queries")
		global_search(self.suffix)
		self.assertEqual(frappe.db.sql("SHOW jit")[0][0], "off")

	def test_global_search_covers_the_entry_type(self):
		entry = self.create()
		for query, mode in (
			("username_pass", "prefix"),
			("e_password", "suffix"),
			("username_password", "exact"),
		):
			with self.subTest(mode=mode):
				rows = global_search(query, mode=mode, page_size=200)["results"]
				self.assertIn(entry["name"], [row["name"] for row in rows])

	def test_empty_filter_does_not_match_an_unreadable_value(self):
		entry = self.create()
		condition = {"field": "username", "operator": "is_empty"}
		filters = {"conditions": [{"field": "name", "operator": "exact", "value": entry["name"]}, condition]}
		self.assertEqual(global_search(filter_groups=filters)["total"], 0)
		condition["operator"] = "is_not_empty"
		self.assertEqual(global_search(filter_groups=filters)["total"], 1)
		condition.update(field="url", operator="is_empty")
		self.assertEqual(global_search(filter_groups=filters)["total"], 1)

	def test_query_plan_shows_structure_without_the_search_text(self):
		# The search has to match something, or no Entry needs to be read at all.
		self.create()
		plan = explain_search(self.suffix)["plan"]
		self.assertNotIn(self.suffix, str(plan))
		self.assertIn("Datavault Entry", str(plan))

	def test_unused_values_are_reported_then_deleted(self):
		entry = self.create()
		unused = find_or_create_value("Username Datavault", f"unused-{self.suffix}")["name"]
		recent = find_or_create_value("Username Datavault", f"recent-{self.suffix}")["name"]
		for name in (unused, entry["username_name"]):
			frappe.db.set_value("Username Datavault", name, "modified", "2020-01-01", update_modified=False)

		self.assertTrue(maintenance.delete_unused_values()["dry_run"])
		self.assertTrue(frappe.db.exists("Username Datavault", unused))
		report = maintenance.delete_unused_values(dry_run=False)
		self.assertGreaterEqual(report["doctypes"]["Username Datavault"]["deleted"], 1)
		self.assertFalse(frappe.db.exists("Username Datavault", unused))
		self.assertIsNone(self.deleted("Username Datavault", unused))
		self.assertTrue(frappe.db.exists("Username Datavault", recent))
		self.assertTrue(frappe.db.exists("Username Datavault", entry["username_name"]))

	def test_purge_removes_only_old_datavault_copies(self):
		old, new = self.create("old", "old"), self.create("new", "new")
		note = frappe.get_doc({"doctype": "Note", "title": f"note-{self.suffix}"}).insert()
		for doctype, name in (
			(PRIMARY_DOCTYPE, old["name"]),
			(PRIMARY_DOCTYPE, new["name"]),
			("Note", note.name),
		):
			frappe.delete_doc(doctype, name)
		for doctype, name in ((PRIMARY_DOCTYPE, old["name"]), ("Note", note.name)):
			frappe.db.set_value(
				"Deleted Document",
				self.deleted(doctype, name),
				"creation",
				"2020-01-01",
				update_modified=False,
			)
		maintenance.purge_deleted_records()
		self.assertIsNotNone(self.deleted(PRIMARY_DOCTYPE, old["name"]))
		maintenance.purge_deleted_records(dry_run=False)
		self.assertIsNone(self.deleted(PRIMARY_DOCTYPE, old["name"]))
		self.assertIsNotNone(self.deleted(PRIMARY_DOCTYPE, new["name"]))
		self.assertIsNotNone(self.deleted("Note", note.name))

	def test_repair_reconnects_entries_to_the_original_password(self):
		original = self.create("original")
		copies, text = [], original["password_name"]
		for index in range(2):
			# What older versions stored for a duplicate, and for a duplicate of it.
			copies.append(
				create_entry(
					data={"type": "USERNAME_PASSWORD"},
					values={"username": f"copy{index}-{self.suffix}", "password": text},
				)
			)
			text = copies[-1]["password_name"]
		found = {row["entry"] for row in maintenance.repair_duplicated_entries()["entries"]}
		self.assertEqual({copy["name"] for copy in copies} - found, set())
		self.assertNotIn(original["name"], found)
		maintenance.repair_duplicated_entries(dry_run=False)
		for entry in (original, *copies):
			self.assertEqual(get_entry(entry["name"])["password"], original["password"])


@unittest.skipIf(frappe is None, "Frappe bench is not available")
class TestDatavaultConcurrency(IntegrationTestCase):
	def setUp(self):
		self.suffix = frappe.generate_hash(length=8)
		self.addCleanup(self.remove_committed_rows)

	def remove_committed_rows(self):
		frappe.db.rollback()
		text = ["like", f"%{self.suffix}%"]
		for fieldname in ("username", "password"):
			doctype, value_field = VALUE_FIELDS[fieldname][:2]
			names = frappe.get_all(doctype, filters={value_field: text}, pluck="name")
			if names:
				frappe.db.delete(PRIMARY_DOCTYPE, {fieldname: ["in", names]})
				frappe.db.delete(doctype, {"name": ["in", names]})
		frappe.db.commit()

	def run_parallel(self, operation, workers=WORKERS):
		site, barrier = frappe.local.site, threading.Barrier(workers, timeout=60)
		outcomes = [None] * workers

		def work(index):
			frappe.init(site, force=True)
			try:
				frappe.connect()
				frappe.set_user("Administrator")
				# Give every connection its snapshot before any of them writes.
				frappe.db.count(PRIMARY_DOCTYPE)
				barrier.wait()
				outcomes[index] = operation(index)
				frappe.db.commit()
			except Exception as exc:
				outcomes[index] = exc
				if getattr(frappe.local, "db", None):
					frappe.db.rollback()
			finally:
				frappe.destroy()

		threads = [threading.Thread(target=work, args=(index,)) for index in range(workers)]
		for thread in threads:
			thread.start()
		for thread in threads:
			thread.join(timeout=120)
		frappe.db.rollback()
		errors = [outcome for outcome in outcomes if outcome is None or isinstance(outcome, Exception)]
		self.assertEqual(errors, [])
		return outcomes

	def test_parallel_entries_with_the_same_password_share_one_record(self):
		password = f"shared-{self.suffix}"
		output = io.StringIO()
		with contextlib.redirect_stderr(output):
			entries = self.run_parallel(
				lambda index: create_entry(
					data={"type": "USERNAME_PASSWORD"},
					values={"username": f"same-{index}-{self.suffix}", "password": password},
				)
			)
		# Frappe prints failed PostgreSQL queries to stderr, which bench writes to a file.
		self.assertNotIn(password, output.getvalue())
		self.assertEqual(len({entry["name"] for entry in entries}), WORKERS)
		self.assertEqual({entry["password"] for entry in entries}, {password})
		self.assertEqual(frappe.db.count("Password Datavault", {"password": password}), 1)

	def test_parallel_bulk_requests_store_every_row_once(self):
		def create(index):
			rows = [
				{
					"type": "USERNAME_PASSWORD",
					"username": f"bulk-{index}-{row}-{self.suffix}",
					# Opposite orders make the requests wait for each other.
					"password": f"bulk-{row if index % 2 else 4 - row}-{self.suffix}",
				}
				for row in range(5)
			]
			return bulk_create_entries(rows)

		for status in self.run_parallel(create, workers=4):
			self.assertEqual((status["processed"], status["failures"]), (5, []))
		usernames = frappe.get_all(
			"Username Datavault", filters={"username": ["like", f"bulk-%{self.suffix}"]}, pluck="name"
		)
		self.assertEqual(len(usernames), 20)
		self.assertEqual(frappe.db.count(PRIMARY_DOCTYPE, {"username": ["in", usernames]}), 20)
		self.assertEqual(
			frappe.db.count("Password Datavault", {"password": ["like", f"bulk-%{self.suffix}"]}), 5
		)


if __name__ == "__main__":
	unittest.main()
