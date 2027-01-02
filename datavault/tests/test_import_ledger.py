"""The artifact ledger: what was imported, what came back, and what went away.

The scanner is real here (SQLite files in a temporary folder); only Frappe is stubbed, with a small
in-memory document store that answers the same filters the ledger uses. That way the rules an
operator depends on — "do not offer it twice", "remember a deleted file" — are tested end to end
rather than against a mock of themselves.
"""

from __future__ import annotations

import importlib
import sys
import tempfile
import types
import unittest
from pathlib import Path

from datavault.tests.test_artifact_scan import make_artifact, make_sqlite

_APP_MODULES = (
	"datavault.import_ledger",
	"datavault.database",
	"datavault.artifact_scan",
	"datavault.db_import_contract",
	"datavault.translation",
	"datavault.datavault_config",
)

try:
	import frappe as _real_frappe
except ImportError:
	_real_frappe = None


def now():
	import datetime

	return datetime.datetime(2026, 12, 27, 12, 0, 0)


class LockWaitTimeout(Exception):
	"""The error MySQLdb raises when another transaction holds a ledger row too long."""

	def __init__(self):
		super().__init__("(1205, 'Lock wait timeout exceeded; try restarting transaction')")
		self.args = (1205, "Lock wait timeout exceeded; try restarting transaction")
		self.errno = 1205


class Store:
	"""One table of documents: the DocType the ledger writes, in memory."""

	def __init__(self):
		self.rows: dict[str, dict] = {}
		self.counter = 0
		self.writes = 0
		self.reads = 0

	def insert(self, values):
		self.counter += 1
		self.writes += 1
		name = f"ARTIFACT-{self.counter:06d}"
		self.rows[name] = {
			"name": name,
			"modified": now(),
			**{key: value for key, value in values.items() if key != "doctype"},
		}
		return name

	def matches(self, row, filters):
		for field, condition in (filters or {}).items():
			value = row.get(field)
			if isinstance(condition, tuple) and condition and condition[0] == "in":
				if value not in condition[1]:
					return False
			elif value != condition:
				return False
		return True

	def get_all(self, doctype, filters=None, fields=None, limit=None, order_by=None, pluck=None):
		self.reads += 1
		found = [row for row in self.rows.values() if self.matches(row, filters)]
		found.sort(key=lambda row: str(row.get("modified")), reverse=True)
		if limit:
			found = found[: int(limit)]
		if pluck:
			return [row.get(pluck) for row in found]
		if fields:
			return [{field: row.get(field) for field in fields} for row in found]
		return [dict(row) for row in found]


@unittest.skipIf(_real_frappe is not None, "isolated source-only ledger stubs")
class LedgerTests(unittest.TestCase):
	def setUp(self):
		self.old_modules = {
			name: module
			for name, module in sys.modules.items()
			if name == "frappe" or name.startswith("frappe.") or name in _APP_MODULES
		}
		for name in list(sys.modules):
			if name == "frappe" or name.startswith("frappe.") or name in _APP_MODULES:
				sys.modules.pop(name, None)

		self.store = Store()
		frappe = types.ModuleType("frappe")
		frappe.__path__ = []
		frappe.ValidationError = type("ValidationError", (Exception,), {})
		frappe.PermissionError = type("PermissionError", (Exception,), {})
		frappe.DoesNotExistError = type("DoesNotExistError", (Exception,), {})
		frappe.QueryTimeoutError = type("QueryTimeoutError", (Exception,), {})
		frappe.conf = types.SimpleNamespace()

		def get_all(doctype, **kwargs):
			return self.store.get_all(doctype, **kwargs)

		def get_value(doctype, name, fields, as_dict=False):
			row = self.store.rows.get(name)
			if row is None:
				return None
			if isinstance(fields, str):
				return row.get(fields)
			# Frappe's `_dict` supports both spellings; a plain dict is what the ledger reads.
			return {field: row.get(field) for field in fields}

		def set_value(doctype, name, values, **kwargs):
			self.store.writes += 1
			self.store.rows[name].update(values)

		def run_sql(query, *args, **kwargs):
			self.sql_statements.append(str(query))
			if str(query).startswith("SELECT") and "innodb_lock_wait_timeout" in str(query):
				return ((50,),)
			return ()

		def throw(message, exception=None, *args, **kwargs):
			raise (exception or Exception)(message)

		store = self.store
		self.commits = 0
		self.rollbacks = 0
		self.sql_statements = []

		class Document:
			def __init__(self, values):
				self.values = values

			def insert(self, **kwargs):
				self.name = store.insert(self.values)
				return self

		frappe.get_all = get_all
		frappe.get_doc = lambda values: Document(values)
		frappe.delete_doc = lambda doctype, name, **kwargs: self.store.rows.pop(name, None)
		frappe.throw = throw
		frappe.db = types.SimpleNamespace(
			get_value=get_value,
			set_value=set_value,
			exists=lambda doctype, name: name in self.store.rows,
			commit=lambda: setattr(self, "commits", self.commits + 1),
			rollback=lambda: setattr(self, "rollbacks", self.rollbacks + 1),
			sql=run_sql,
			db_type="mariadb",
		)
		utils = types.ModuleType("frappe.utils")
		utils.cint = lambda value=0: int(value or 0)
		utils.now_datetime = now
		utils.get_datetime = lambda value: value if hasattr(value, "year") else None
		frappe.utils = utils

		sys.modules["frappe"] = frappe
		sys.modules["frappe.utils"] = utils
		self.frappe = frappe

		self.folder = Path(tempfile.mkdtemp())
		self.addCleanup(lambda: __import__("shutil").rmtree(self.folder, ignore_errors=True))
		self.frappe.conf.datavault_import_artifacts_path = str(self.folder)
		self.ledger = importlib.import_module("datavault.import_ledger")

	def tearDown(self):
		for name in list(sys.modules):
			if name == "frappe" or name.startswith("frappe.") or name in _APP_MODULES:
				sys.modules.pop(name, None)
		sys.modules.update(self.old_modules)

	def rows(self):
		return {row["file_name"]: row for row in self.store.rows.values()}

	# Discovery through the ledger

	def test_a_new_folder_is_recorded_and_offered(self):
		make_artifact(self.folder / "jan.sqlite", rows=4)
		make_sqlite(self.folder / "not-ours.db")
		report = self.ledger.queue()
		self.assertTrue(report["exists"])
		self.assertEqual([row["file_name"] for row in report["sections"]["ready"]], ["jan.sqlite"])
		self.assertEqual([row["file_name"] for row in report["sections"]["unsupported"]], ["not-ours.db"])
		self.assertEqual(report["counts"]["discovered"], 1)

	def test_scanning_twice_does_not_create_a_second_row(self):
		make_artifact(self.folder / "jan.sqlite")
		self.ledger.queue()
		first = len(self.store.rows)
		self.ledger.queue()
		self.assertEqual(len(self.store.rows), first)

	def test_a_scan_that_finds_nothing_new_does_not_rewrite_the_rows(self):
		self.two_artifacts()
		self.ledger.queue()
		before = self.store.writes
		self.ledger.queue()
		self.assertEqual(self.store.writes, before, "a page load must not write every row")

	def test_a_file_above_the_row_count_bound_is_offered_without_a_count(self):
		path = make_artifact(self.folder / "jan.sqlite", rows=4)
		self.frappe.conf.datavault_import_count_rows_max_mb = 0.000001
		report = self.ledger.queue()
		row = self.rows()["jan.sqlite"]
		self.assertEqual(row["rows_total"], 0, "a file above the bound is not counted")
		self.assertEqual(row["state"], "Discovered", "not counting it changes nothing else")
		self.assertEqual([item["file_name"] for item in report["sections"]["ready"]], ["jan.sqlite"])
		self.frappe.conf.datavault_import_count_rows_max_mb = 0
		path.write_bytes(path.read_bytes() + b"\0" * 8192)
		self.ledger.queue()
		self.assertEqual(self.rows()["jan.sqlite"]["rows_total"], 4, "with no bound, the count is read")

	def test_a_second_page_load_does_not_open_the_databases(self):
		self.two_artifacts()
		scanner = importlib.import_module("datavault.artifact_scan")
		opened = []
		original = scanner.open_readonly
		scanner.open_readonly = lambda path, **kwargs: opened.append(path) or original(path, **kwargs)
		self.addCleanup(setattr, scanner, "open_readonly", original)
		self.ledger.queue()
		self.assertTrue(opened, "the first load reads the folder it has never seen")
		opened.clear()
		self.ledger.queue()
		self.assertEqual(opened, [], "a folder nobody touched is not reopened, however big it is")

	def test_an_hour_old_row_gets_its_last_seen_refreshed(self):
		import datetime

		make_artifact(self.folder / "jan.sqlite")
		self.ledger.queue()
		row = self.store.rows[next(iter(self.store.rows))]
		row["last_seen"] = datetime.datetime(2026, 12, 26, 12, 0, 0)
		self.ledger.queue()
		self.assertEqual(row["last_seen"], now())

	def two_artifacts(self):
		make_artifact(self.folder / "jan.sqlite", rows=3)
		make_artifact(self.folder / "feb.sqlite", rows=5)

	def test_a_poll_reads_the_ledger_without_rescanning_the_folder(self):
		make_artifact(self.folder / "jan.sqlite")
		self.ledger.queue()
		calls = []
		original = self.ledger.scan
		self.ledger.scan = lambda *args, **kwargs: calls.append(args) or {
			"root": str(self.folder),
			"exists": True,
			"candidates": [],
			"counts": {"files": 0},
		}
		self.addCleanup(setattr, self.ledger, "scan", original)

		report = self.ledger.queue(refresh=0)
		self.assertEqual(calls, [], "a poll must not scan the disk")
		self.assertEqual([row["file_name"] for row in report["sections"]["ready"]], ["jan.sqlite"])
		self.assertEqual(report["counts"]["files_in_folder"], 1)

	def test_a_scan_of_an_untouched_file_keeps_the_row_count_it_stored(self):
		make_artifact(self.folder / "jan.sqlite", rows=3)
		self.ledger.queue()
		name = self.rows()["jan.sqlite"]["name"]
		self.store.rows[name]["rows_total"] = 99
		self.ledger.queue()
		self.assertEqual(self.store.rows[name]["rows_total"], 99, "an unchanged file is not recounted")

	def test_a_rewritten_file_is_recounted_and_offered_again(self):
		make_artifact(self.folder / "jan.sqlite", rows=3)
		self.ledger.queue()
		self.ledger.claim(self.rows()["jan.sqlite"]["name"])
		self.ledger.complete(
			self.rows()["jan.sqlite"]["name"], {"state": "completed", "processed": 3, "failed": 0}
		)
		make_artifact(self.folder / "jan.sqlite", rows=25)
		report = self.ledger.queue()
		row = self.rows()["jan.sqlite"]
		self.assertEqual(row["state"], "Changed")
		self.assertEqual(row["rows_total"], 25)
		self.assertEqual([item["state"] for item in report["sections"]["ready"]], ["Changed"])

	def test_a_reservation_whose_job_died_is_released(self):
		import datetime

		name = self._ready(rows=3)
		self.ledger.reserve([name], "job-that-never-ran")
		self.assertEqual(self.rows()["jan.sqlite"]["state"], "Queued")
		self.assertEqual(self.ledger.queue(refresh=0)["sections"]["queued"][0]["state"], "Queued")
		self.assertEqual(self.ledger.queue(refresh=0)["sections"]["ready"], [])
		self.store.rows[name]["modified"] = datetime.datetime(2026, 12, 26, 12, 0, 0)
		self.ledger.sweep()
		row = self.rows()["jan.sqlite"]
		self.assertEqual(row["state"], "Discovered", "the file is offered again")
		self.assertIn("queued import never started", row["last_error"])
		self.assertEqual(row["import_job"], "")

	def test_a_queued_row_cannot_be_claimed_by_another_job(self):
		name = self._ready(rows=2)
		self.ledger.reserve([name], "job-one")
		with self.assertRaises(Exception):
			self.ledger.claim(name, "upsert", job_key="job-two")
		claimed = self.ledger.claim(name, "upsert", job_key="job-one")
		self.assertEqual(claimed["state"], "Importing")

	def test_reserving_leaves_an_imported_file_alone(self):
		name = self._ready(rows=2)
		self.ledger.claim(name)
		self.ledger.complete(name, {"state": "completed", "processed": 2, "failed": 0})
		self.assertEqual(self.ledger.reserve([name], "job-three"), [])

	def test_a_file_the_scan_did_not_reach_keeps_its_state(self):
		name = self._ready(rows=3)
		self.ledger.claim(name)
		self.ledger.complete(name, {"state": "completed", "processed": 3, "failed": 0})
		report = {
			"root": str(self.folder),
			"exists": True,
			"candidates": [
				{
					"path": str(self.folder / "jan.sqlite"),
					"name": "jan.sqlite",
					"folder": "",
					"size": 4096,
					"modified": 0,
					"fingerprint": "",
					"kind": "other",
					"reason": "deferred",
					"rows": None,
					"deferred": True,
				},
				{
					"path": str(self.folder / "not-yet-read.sqlite"),
					"name": "not-yet-read.sqlite",
					"folder": "",
					"size": 2048,
					"modified": 0,
					"fingerprint": "",
					"kind": "other",
					"reason": "deferred",
					"rows": None,
					"deferred": True,
				},
			],
		}
		self.ledger.sync(report)
		self.assertEqual(self.rows()["jan.sqlite"]["state"], "Imported", "a deferred file is not a verdict")
		self.assertNotIn("not-yet-read.sqlite", self.rows())

	def test_a_folder_of_files_costs_a_fixed_number_of_queries(self):
		for index in range(6):
			make_artifact(self.folder / f"a{index}.sqlite", rows=index + 1)
		self.ledger.queue()
		self.store.reads = 0
		self.ledger.queue()
		self.assertLessEqual(self.store.reads, 6, "the ledger is read in batches, not per file")

	def test_a_file_dropped_in_later_appears_on_the_next_refresh(self):
		make_artifact(self.folder / "jan.sqlite")
		self.ledger.queue()
		make_artifact(self.folder / "feb.sqlite")
		ready = {row["file_name"] for row in self.ledger.queue()["sections"]["ready"]}
		self.assertEqual(ready, {"jan.sqlite", "feb.sqlite"})

	# Import lifecycle

	def _ready(self, name="jan.sqlite", rows=3):
		make_artifact(self.folder / name, rows=rows)
		self.ledger.queue()
		return self.rows()[name]["name"]

	def test_claiming_marks_the_row_without_importing_it(self):
		row = self.ledger.claim(self._ready())
		self.assertEqual(row["state"], "Importing")
		self.assertEqual(self.rows()["jan.sqlite"]["state"], "Importing")

	def test_a_completed_import_is_remembered_with_its_counts(self):
		name = self._ready(rows=7)
		self.ledger.claim(name)
		self.ledger.complete(
			name, {"state": "completed", "processed": 7, "failed": 0, "total": 7, "job_id": "job-1"}
		)
		row = self.rows()["jan.sqlite"]
		self.assertEqual((row["state"], row["rows_processed"], row["import_job"]), ("Imported", 7, "job-1"))
		self.assertEqual(
			self.ledger.queue()["sections"]["ready"], [], "an imported artifact is not offered again"
		)
		self.assertEqual(len(self.ledger.queue()["sections"]["imported"]), 1)

	def test_a_failed_import_stays_visible_and_ready(self):
		name = self._ready()
		self.ledger.claim(name)
		self.ledger.fail(name, "the artifact is not readable")
		report = self.ledger.queue()
		self.assertEqual([row["state"] for row in report["sections"]["ready"]], ["Failed"])
		self.assertIn("not readable", self.rows()["jan.sqlite"]["last_error"])

	def test_a_finished_import_with_errors_counts_as_imported(self):
		name = self._ready()
		self.ledger.claim(name)
		self.ledger.complete(name, {"state": "completed_with_errors", "processed": 3, "failed": 1})
		self.assertEqual(self.rows()["jan.sqlite"]["state"], "Imported")

	def test_a_claimed_row_cannot_be_claimed_again(self):
		name = self._ready()
		self.ledger.claim(name)
		with self.assertRaises(self.frappe.ValidationError):
			self.ledger.claim(name)

	def test_claiming_a_file_that_vanished_marks_it_missing(self):
		name = self._ready()
		(self.folder / "jan.sqlite").unlink()
		with self.assertRaises(self.frappe.ValidationError):
			self.ledger.claim(name)
		self.assertEqual(self.rows()["jan.sqlite"]["state"], "Missing")

	def test_a_dry_run_leaves_the_artifact_ready(self):
		name = self._ready()
		self.ledger.claim(name)
		self.ledger.restore_after_dry_run(name, "job-dry")
		row = self.rows()["jan.sqlite"]
		self.assertEqual((row["state"], row["import_job"]), ("Discovered", "job-dry"))

	# Deletion and return

	def test_deleting_an_imported_file_keeps_the_row_and_takes_it_out_of_the_list(self):
		name = self._ready()
		self.ledger.claim(name)
		self.ledger.complete(name, {"state": "completed", "processed": 3, "failed": 0})
		(self.folder / "jan.sqlite").unlink()
		report = self.ledger.queue()
		self.assertEqual(report["sections"]["ready"], [])
		self.assertEqual([row["state"] for row in report["sections"]["missing"]], ["Missing"])
		self.assertEqual(report["counts"]["missing"], 1)

	def test_a_file_that_comes_back_is_still_imported_not_offered_again(self):
		name = self._ready()
		self.ledger.claim(name)
		self.ledger.complete(name, {"state": "completed", "processed": 3, "failed": 0})
		content = (self.folder / "jan.sqlite").read_bytes()
		(self.folder / "jan.sqlite").unlink()
		self.ledger.queue()
		(self.folder / "jan.sqlite").write_bytes(content)
		report = self.ledger.queue()
		self.assertEqual(report["sections"]["ready"], [])
		self.assertEqual([row["state"] for row in report["sections"]["imported"]], ["Imported"])

	def test_a_changed_file_is_offered_again_as_changed(self):
		name = self._ready(rows=3)
		self.ledger.claim(name)
		self.ledger.complete(name, {"state": "completed", "processed": 3, "failed": 0})
		make_artifact(self.folder / "jan.sqlite", rows=50)
		report = self.ledger.queue()
		self.assertEqual([row["state"] for row in report["sections"]["ready"]], ["Changed"])
		self.assertEqual(report["sections"]["imported"], [])

	def test_the_same_content_in_another_folder_is_not_imported_twice(self):
		name = self._ready()
		self.ledger.claim(name)
		self.ledger.complete(name, {"state": "completed", "processed": 3, "failed": 0})
		other = self.folder / "archive"
		other.mkdir()
		(other / "jan-copy.sqlite").write_bytes((self.folder / "jan.sqlite").read_bytes())
		report = self.ledger.queue()
		self.assertEqual(report["sections"]["ready"], [], "a copy is not a new database")
		copy_row = self.rows()["jan-copy.sqlite"]
		self.assertEqual(copy_row["state"], "Imported")
		self.assertTrue(copy_row["duplicate_of"])

	def test_a_stalled_claim_returns_to_the_queue(self):
		import datetime

		name = self._ready()
		self.ledger.claim(name)
		self.store.rows[name]["modified"] = datetime.datetime(2026, 12, 26, 12, 0, 0)
		report = self.ledger.queue()
		self.assertEqual([row["state"] for row in report["sections"]["ready"]], ["Discovered"])
		self.assertIn("did not report back", self.rows()["jan.sqlite"]["last_error"])

	def test_forgetting_a_row_makes_the_file_ready_again(self):
		name = self._ready()
		self.ledger.claim(name)
		self.ledger.complete(name, {"state": "completed", "processed": 3, "failed": 0})
		self.ledger.forget(name)
		self.assertEqual([row["state"] for row in self.ledger.queue()["sections"]["ready"]], ["Discovered"])

	def test_a_folder_that_does_not_exist_is_reported_not_raised(self):
		self.frappe.conf.datavault_import_artifacts_path = str(self.folder / "nowhere")
		report = self.ledger.queue()
		self.assertFalse(report["exists"])
		self.assertEqual(report["sections"]["ready"], [])

	def test_the_configured_folder_is_the_default_and_can_be_overridden(self):
		make_artifact(self.folder / "jan.sqlite")
		other = Path(tempfile.mkdtemp())
		self.addCleanup(lambda: __import__("shutil").rmtree(other, ignore_errors=True))
		make_artifact(other / "elsewhere.sqlite", rows=9)
		self.assertEqual(self.ledger.configured_folder(), self.folder)
		self.assertEqual(
			[row["file_name"] for row in self.ledger.queue()["sections"]["ready"]], ["jan.sqlite"]
		)
		self.assertEqual(
			[row["file_name"] for row in self.ledger.queue(folder=other)["sections"]["ready"]],
			["elsewhere.sqlite"],
		)

	# Lock contention on the page-load path

	def _contend(self, predicate, times=1):
		"""Make `set_value` fail like InnoDB's lock wait timeout on matching writes."""

		original = self.frappe.db.set_value
		seen = []

		def wrapped(doctype, name, values, **kwargs):
			if predicate(name, values) and len(seen) < times:
				seen.append((name, values))
				error = LockWaitTimeout()
				raise self.frappe.QueryTimeoutError(error) from error
			return original(doctype, name, values, **kwargs)

		self.frappe.db.set_value = wrapped
		return seen

	def test_discovery_commits_each_row_as_it_is_written(self):
		self.two_artifacts()
		self.ledger.queue()
		self.assertEqual(
			self.commits, self.store.writes, "every ledger write releases its row lock at once"
		)
		self.assertGreaterEqual(self.commits, 2)
		before = self.commits
		self.ledger.claim(self.rows()["jan.sqlite"]["name"])
		self.assertEqual(self.commits, before, "a claim keeps its caller's transaction")

	def test_a_short_session_lock_wait_is_set_and_restored(self):
		make_artifact(self.folder / "jan.sqlite")
		self.ledger.queue()
		self.assertIn("SET SESSION innodb_lock_wait_timeout = 5", self.sql_statements)
		self.assertIn("SET SESSION innodb_lock_wait_timeout = 50", self.sql_statements)
		self.assertLess(
			self.sql_statements.index("SET SESSION innodb_lock_wait_timeout = 5"),
			self.sql_statements.index("SET SESSION innodb_lock_wait_timeout = 50"),
		)

	def test_postgres_discovery_leaves_the_session_alone(self):
		self.frappe.db.db_type = "postgres"
		make_artifact(self.folder / "jan.sqlite")
		self.ledger.queue()
		self.assertEqual(self.sql_statements, [])

	def test_a_contended_state_change_retries_then_reports_a_notice(self):
		name = self._ready(rows=3)
		self.ledger.claim(name)
		self.ledger.complete(name, {"state": "completed", "processed": 3, "failed": 0})
		(self.folder / "jan.sqlite").unlink()
		self._contend(lambda row_name, values: "state" in values, times=2)
		report = self.ledger.queue()
		self.assertEqual(report["deferred"], 1)
		self.assertEqual(self.rollbacks, 1, "the retry starts from a fresh transaction")
		self.assertIn("busy", report["error"])
		self.assertEqual(report["sections"]["missing"], [], "the row is left for the next scan")

	def test_a_contended_write_that_succeeds_on_retry_leaves_no_notice(self):
		name = self._ready(rows=3)
		self.ledger.claim(name)
		self.ledger.complete(name, {"state": "completed", "processed": 3, "failed": 0})
		(self.folder / "jan.sqlite").unlink()
		self._contend(lambda row_name, values: "state" in values, times=1)
		report = self.ledger.queue()
		self.assertEqual(report["deferred"], 0)
		self.assertEqual(report["error"], "")
		self.assertEqual([row["state"] for row in report["sections"]["missing"]], ["Missing"])

	def test_a_contended_last_seen_refresh_is_skipped_without_an_error(self):
		import datetime

		make_artifact(self.folder / "jan.sqlite")
		self.ledger.queue()
		row = self.store.rows[next(iter(self.store.rows))]
		row["last_seen"] = datetime.datetime(2026, 12, 26, 12, 0, 0)
		attempts = self._contend(lambda row_name, values: set(values) == {"last_seen"})
		report = self.ledger.queue()
		self.assertEqual(len(attempts), 1, "an informational refresh is not retried")
		self.assertEqual(report["error"], "")
		self.assertEqual(report["deferred"], 0)

	def test_last_seen_refreshes_are_capped_and_rotate_from_the_oldest(self):
		import datetime

		for name in ("a.sqlite", "b.sqlite", "c.sqlite"):
			make_artifact(self.folder / name)
		self.ledger.queue()
		old = self.ledger.LAST_SEEN_REFRESH_LIMIT
		self.ledger.LAST_SEEN_REFRESH_LIMIT = 2
		self.addCleanup(setattr, self.ledger, "LAST_SEEN_REFRESH_LIMIT", old)
		for name, days in (("a.sqlite", 3), ("b.sqlite", 2), ("c.sqlite", 1)):
			self.rows()[name]["last_seen"] = now() - datetime.timedelta(days=days)
		self.store.writes = 0
		self.ledger.queue()
		self.assertEqual(self.store.writes, 2, "one page load refreshes at most a bounded slice")
		self.assertEqual(self.rows()["c.sqlite"]["last_seen"], now() - datetime.timedelta(days=1))
		self.store.writes = 0
		self.ledger.queue()
		self.assertEqual(self.store.writes, 1, "the next page load reaches the remaining row")
		self.assertEqual(self.rows()["c.sqlite"]["last_seen"], now())


if __name__ == "__main__":
	unittest.main()
