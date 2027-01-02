"""The folder endpoints: what they enqueue, what they record, and what they refuse.

The ledger and the scanner are real (a temporary folder of real SQLite files); only Frappe and the
importer are stubbed. That combination is the interesting one: it proves that queuing a folder marks
the rows, that the worker's outcome lands in the ledger, and that a second click cannot import the
same files twice.
"""

from __future__ import annotations

import importlib
import sys
import tempfile
import types
import unittest
from pathlib import Path

from datavault.db_import_contract import ARTIFACT_COLUMNS
from datavault.tests.test_artifact_scan import make_artifact, make_sqlite

_APP_MODULES = (
	"datavault.api.import_queue",
	"datavault.import_ledger",
	"datavault.database",
	"datavault.artifact_scan",
	"datavault.db_import",
	"datavault.db_import_contract",
	"datavault.translation",
	"datavault.datavault_config",
)

try:
	import frappe as _real_frappe
except ImportError:
	_real_frappe = None


@unittest.skipIf(_real_frappe is not None, "isolated source-only queue stubs")
class ImportQueueTests(unittest.TestCase):
	def setUp(self):
		self.old_modules = {
			name: module
			for name, module in sys.modules.items()
			if name == "frappe" or name.startswith("frappe.") or name in _APP_MODULES
		}
		for name in list(sys.modules):
			if name == "frappe" or name.startswith("frappe.") or name in _APP_MODULES:
				sys.modules.pop(name, None)

		self.rows = {}
		self.counter = 0
		self.enqueued = []
		self.imports = []
		self.during_import = []
		self.denied = False
		self.methods = {}
		self.logs = []

		frappe = types.ModuleType("frappe")
		frappe.__path__ = []
		frappe.ValidationError = type("ValidationError", (Exception,), {})
		frappe.PermissionError = type("PermissionError", (Exception,), {})
		frappe.DoesNotExistError = type("DoesNotExistError", (Exception,), {})
		frappe.conf = types.SimpleNamespace()
		frappe.session = types.SimpleNamespace(user="operator@example.com")

		def whitelist(methods=None, **kwargs):
			def register(function):
				self.methods[function.__name__] = function
				return function

			return register

		def throw(message, exception=None, *args, **kwargs):
			raise (exception or Exception)(message)

		store = self

		class Document:
			def __init__(self, values):
				self.values = values

			def insert(self, **kwargs):
				store.counter += 1
				self.name = f"ARTIFACT-{store.counter:06d}"
				store.rows[self.name] = {"name": self.name, "modified": "2026-12-27 12:00:00", **self.values}
				return self

		def get_all(doctype, filters=None, fields=None, limit=None, order_by=None, pluck=None):
			found = [row for row in self.rows.values() if _matches(row, filters)]
			found.sort(key=lambda row: str(row.get("modified")), reverse=True)
			if limit:
				found = found[: int(limit)]
			if pluck:
				return [row.get(pluck) for row in found]
			if fields:
				return [{field: row.get(field) for field in fields} for row in found]
			return [dict(row) for row in found]

		def set_value(doctype, name, values, **kwargs):
			self.rows[name].update(values)

		frappe.whitelist = whitelist
		frappe.throw = throw
		frappe.get_all = get_all
		frappe.get_doc = lambda values: Document(values)
		frappe.delete_doc = lambda doctype, name, **kwargs: self.rows.pop(name, None)
		frappe.enqueue = lambda method, **kwargs: self.enqueued.append({"method": method, **kwargs})
		frappe.logger = lambda name=None: types.SimpleNamespace(
			info=self.logs.append, warning=self.logs.append
		)
		frappe.generate_hash = lambda length=10: "hash"
		frappe.db = types.SimpleNamespace(
			get_value=lambda doctype, name, fields, as_dict=False: {
				field: self.rows[name].get(field) for field in fields
			},
			set_value=set_value,
			exists=lambda doctype, name: name in self.rows,
		)
		utils = types.ModuleType("frappe.utils")
		utils.cint = lambda value=0: int(value or 0)
		utils.now_datetime = lambda: __import__("datetime").datetime(2026, 12, 27, 12, 0, 0)
		utils.get_datetime = lambda value: (
			value if hasattr(value, "year") else __import__("datetime").datetime(2026, 12, 27, 12, 0, 0)
		)
		frappe.utils = utils
		sys.modules["frappe"] = frappe
		sys.modules["frappe.utils"] = utils
		self.frappe = frappe

		importer = types.ModuleType("datavault.db_import")
		importer.DEFAULT_BATCH_SIZE = 500
		# The real budget rule: this module reads it from the build at call time, and a build
		# without it must fall back to the floor rather than fail the click.
		importer.job_timeout_seconds = lambda rows=0: min(
			48 * 60 * 60, max(2 * 60 * 60, int(max(0, rows) / 24 * 6))
		)

		def require_import_permission():
			if self.denied:
				raise frappe.PermissionError("not allowed")

		def import_database(**kwargs):
			self.imports.append(kwargs)
			# What the ledger says while this file is being imported.
			self.during_import.append(self.states())
			return {
				"job_id": f"job-{len(self.imports)}",
				"state": "completed",
				"processed": 3,
				"failed": 0,
				"total": 3,
				"import_type": kwargs.get("import_type"),
			}

		importer.require_import_permission = require_import_permission
		importer.import_database = import_database
		importer._safe_error = lambda error: str(error)
		sys.modules["datavault.db_import"] = importer

		self.folder = Path(tempfile.mkdtemp())
		self.addCleanup(lambda: __import__("shutil").rmtree(self.folder, ignore_errors=True))
		self.frappe.conf.datavault_import_artifacts_path = str(self.folder)
		self.ledger = importlib.import_module("datavault.import_ledger")
		self.queue = importlib.import_module("datavault.api.import_queue")

	def tearDown(self):
		for name in list(sys.modules):
			if name == "frappe" or name.startswith("frappe.") or name in _APP_MODULES:
				sys.modules.pop(name, None)
		sys.modules.update(self.old_modules)

	def states(self):
		return {row["file_name"]: row["state"] for row in self.rows.values()}

	def two_artifacts(self):
		make_artifact(self.folder / "jan.sqlite", rows=3)
		make_artifact(self.folder / "feb.sqlite", rows=5)

	# Permission

	def test_an_older_import_module_is_still_usable(self):
		"""A folder page can be newer than `db_import`: the private check is the same question."""

		importer = sys.modules["datavault.db_import"]
		calls = []
		importer._require_import_permission = lambda: calls.append(True)
		del importer.require_import_permission
		sys.modules.pop("datavault.api.import_queue")
		self.queue = importlib.import_module("datavault.api.import_queue")

		make_artifact(self.folder / "jan.sqlite")
		report = self.queue.artifact_queue()
		self.assertEqual([row["file_name"] for row in report["sections"]["ready"]], ["jan.sqlite"])
		self.assertEqual(calls, [True])

	def test_a_module_without_any_permission_check_says_what_to_do(self):
		importer = sys.modules["datavault.db_import"]
		del importer.require_import_permission
		sys.modules.pop("datavault.api.import_queue")
		self.queue = importlib.import_module("datavault.api.import_queue")

		with self.assertRaises(self.frappe.ValidationError) as context:
			self.queue.artifact_queue()
		self.assertIn("partly updated", str(context.exception))
		self.assertIn("bench restart", str(context.exception))

	def test_the_folder_endpoints_ask_for_the_import_permission(self):
		self.denied = True
		for call in (
			lambda: self.queue.artifact_queue(),
			lambda: self.queue.artifact_detail("ARTIFACT-000001"),
			lambda: self.queue.import_artifacts(),
			lambda: self.queue.forget_artifact("ARTIFACT-000001"),
		):
			with self.subTest(call=call), self.assertRaises(self.frappe.PermissionError):
				call()

	# The list

	def test_the_worker_limit_follows_the_rows_the_files_hold(self):
		# Half a billion rows cannot be imported inside a fixed twelve hours; the limit follows
		# the work so that the worker's own clock is never what ends a folder import.
		self.assertEqual(self.queue._queue_timeout([{"rows": 502_000_000}]), 48 * 60 * 60)
		self.assertEqual(self.queue._queue_timeout([{"rows": 10}]), self.queue.QUEUE_JOB_TIMEOUT)
		self.assertEqual(self.queue._queue_timeout([]), self.queue.QUEUE_JOB_TIMEOUT)

	def test_the_queue_separates_ready_from_unsupported(self):
		self.two_artifacts()
		make_sqlite(self.folder / "other.db")
		report = self.queue.artifact_queue()
		self.assertEqual(
			sorted(row["file_name"] for row in report["sections"]["ready"]), ["feb.sqlite", "jan.sqlite"]
		)
		self.assertEqual([row["file_name"] for row in report["sections"]["unsupported"]], ["other.db"])
		self.assertEqual(report["folder"], str(self.folder))
		self.assertTrue(report["exists"])

	def test_a_refresh_can_be_skipped_during_a_long_run(self):
		self.two_artifacts()
		self.queue.artifact_queue()
		make_artifact(self.folder / "later.sqlite")
		unrefreshed = self.queue.artifact_queue(refresh=0)
		self.assertEqual(len(unrefreshed["sections"]["ready"]), 2, "the ledger, not the disk, is shown")
		refreshed = self.queue.artifact_queue(refresh=1)
		self.assertEqual(len(refreshed["sections"]["ready"]), 3)

	# Inline import

	def test_an_inline_import_records_every_artifact(self):
		self.two_artifacts()
		self.queue.artifact_queue()
		result = self.queue.import_artifacts(background=0)
		self.assertEqual(result["count"], 2)
		self.assertEqual(len(self.imports), 2)
		self.assertEqual({call["import_type"] for call in self.imports}, {"upsert"})
		self.assertEqual(sorted(self.states().values()), ["Imported", "Imported"])
		self.assertEqual(len(self.enqueued), 0)

	def test_a_second_inline_import_has_nothing_to_do(self):
		self.two_artifacts()
		self.queue.artifact_queue()
		self.queue.import_artifacts(background=0)
		with self.assertRaises(self.frappe.ValidationError):
			self.queue.import_artifacts(background=0)

	def test_a_dry_run_leaves_every_artifact_ready(self):
		self.two_artifacts()
		self.queue.artifact_queue()
		result = self.queue.import_artifacts(background=0, dry_run=1)
		self.assertEqual([row["state"] for row in result["results"]], ["dry_run", "dry_run"])
		self.assertEqual(set(self.states().values()), {"Discovered"})
		self.assertEqual(len(self.queue.artifact_queue(refresh=0)["sections"]["ready"]), 2)

	def test_named_artifacts_are_imported_in_the_order_given(self):
		self.two_artifacts()
		report = self.queue.artifact_queue()
		wanted = [row["name"] for row in report["sections"]["ready"]]
		self.queue.import_artifacts(names=wanted[:1], background=0)
		self.assertEqual(len(self.imports), 1)
		self.assertEqual(
			self.imports[0]["source_path"], str(self.folder / report["sections"]["ready"][0]["file_name"])
		)

	def test_an_artifact_that_is_not_ready_is_refused_by_name(self):
		self.two_artifacts()
		self.queue.artifact_queue()
		with self.assertRaises(self.frappe.ValidationError) as context:
			self.queue.import_artifacts(names=["ARTIFACT-999999"], background=0)
		self.assertIn("ARTIFACT-999999", str(context.exception))

	def test_names_arrive_as_json_or_as_a_single_name(self):
		self.two_artifacts()
		report = self.queue.artifact_queue()
		first = report["sections"]["ready"][0]["name"]
		self.assertEqual(self.queue._names(f'["{first}"]'), [first])
		self.assertEqual(self.queue._names(first), [first])
		self.assertEqual(self.queue._names(["a", " b "]), ["a", "b"])
		self.assertEqual(self.queue._names('[" a ", "b"]'), ["a", "b"])
		self.assertEqual(self.queue._names("not-json"), ["not-json"])
		self.assertEqual(self.queue._names(""), [])
		self.assertEqual(self.queue._names(None), [])

	# Queued import

	def test_queuing_reserves_the_rows_and_enqueues_one_job(self):
		self.two_artifacts()
		self.queue.artifact_queue()
		result = self.queue.import_artifacts(background=1)
		self.assertEqual(result["count"], 2)
		self.assertEqual(len(self.enqueued), 1)
		job = self.enqueued[0]
		self.assertEqual(job["method"], "datavault.api.import_queue.run_claimed_imports")
		self.assertEqual(job["queue"], "long")
		self.assertEqual(job["user"], "operator@example.com")
		self.assertEqual(len(job["artifacts"]), 2)
		self.assertEqual(job["job_key"], result["job_key"])
		self.assertEqual(
			set(self.states().values()),
			{"Queued"},
			"a file waiting its turn in the job is queued, not importing",
		)
		with self.assertRaises(self.frappe.ValidationError):
			self.queue.import_artifacts(background=1)

	def test_the_worker_claims_each_file_only_when_it_starts_it(self):
		self.two_artifacts()
		self.queue.artifact_queue()
		job = self.queue.import_artifacts(background=1)
		self.queue.run_claimed_imports(job["queued"], user="operator@example.com", job_key=job["job_key"])
		self.assertEqual(set(self.states().values()), {"Imported"})
		self.assertEqual(len(self.imports), 2)
		first, second = self.during_import
		self.assertEqual(sorted(first.values()), ["Importing", "Queued"], "one file imports, the other waits")
		self.assertEqual(sorted(second.values()), ["Imported", "Importing"])

	def test_a_queued_file_belongs_to_its_own_job(self):
		self.two_artifacts()
		self.queue.artifact_queue()
		job = self.queue.import_artifacts(background=1)
		result = self.queue.run_claimed_imports(
			job["queued"], user="operator@example.com", job_key="another-job"
		)
		self.assertEqual({item["state"] for item in result["results"]}, {"refused"})
		self.assertEqual(set(self.states().values()), {"Queued"}, "the reservation survives")

	def test_a_job_that_fails_every_file_records_them_one_by_one(self):
		self.two_artifacts()
		self.queue.artifact_queue()

		def die(**kwargs):
			raise RuntimeError("the artifact is busy")

		self.queue.import_database = die
		job = self.queue.import_artifacts(background=1)
		result = self.queue.run_claimed_imports(
			job["queued"], user="operator@example.com", job_key=job["job_key"]
		)
		self.assertEqual([item["state"] for item in result["results"]], ["failed", "failed"])
		self.assertEqual(
			set(self.states().values()), {"Failed"}, "nothing is left looking queued or importing"
		)

	def test_the_worker_refuses_another_users_job(self):
		with self.assertRaises(self.frappe.PermissionError):
			self.queue.run_claimed_imports([], user="someone-else@example.com")

	def test_a_failed_import_is_recorded_as_failed_and_offered_again(self):
		self.two_artifacts()
		self.queue.artifact_queue()

		def explode(**kwargs):
			raise RuntimeError("the artifact is busy")

		self.queue.import_database = explode
		result = self.queue.import_artifacts(background=0)
		self.assertEqual({row["state"] for row in result["results"]}, {"failed"})
		self.assertEqual(set(self.states().values()), {"Failed"})
		self.assertEqual(len(self.queue.artifact_queue(refresh=0)["sections"]["ready"]), 2)

	# Detail and forgetting

	def test_detail_reports_the_file_and_its_rows(self):
		make_artifact(self.folder / "jan.sqlite", rows=11)
		report = self.queue.artifact_queue()
		name = report["sections"]["ready"][0]["name"]
		detail = self.queue.artifact_detail(name)
		self.assertTrue(detail["present"])
		self.assertEqual(detail["description"]["rows"], 11)
		self.assertEqual(detail["description"]["kind"], "datavault")

	def test_detail_of_a_deleted_file_says_it_is_gone(self):
		make_artifact(self.folder / "jan.sqlite")
		name = self.queue.artifact_queue()["sections"]["ready"][0]["name"]
		(self.folder / "jan.sqlite").unlink()
		detail = self.queue.artifact_detail(name)
		self.assertFalse(detail["present"])
		self.assertIsNone(detail["description"])

	def test_forgetting_a_row_offers_the_file_again(self):
		make_artifact(self.folder / "jan.sqlite")
		name = self.queue.artifact_queue()["sections"]["ready"][0]["name"]
		self.queue.forget_artifact(name)
		self.assertEqual(self.rows, {})
		self.assertEqual(len(self.queue.artifact_queue()["sections"]["ready"]), 1)


def _row(row_id, **values):
	row = dict.fromkeys(ARTIFACT_COLUMNS)
	row["row_id"] = row_id
	row.update(values)
	return row


def _email_row(row_id, email, password="secret"):
	return _row(
		row_id,
		type="EMAIL_PASSWORD",
		naming_series="DER-.####",
		email_address=email,
		password=password,
	)


@unittest.skipIf(_real_frappe is None, "Frappe bench is not available")
class ImportFolderBenchTests(unittest.TestCase):
	"""The folder flow on a real site: files are imported once, and a file that goes is remembered.

	bench --site <site> run-tests --app datavault --module datavault.tests.test_import_queue
	"""

	def setUp(self):
		import shutil
		import uuid

		from datavault import import_ledger
		from datavault.api import import_queue

		self.frappe = _real_frappe
		self.ledger = import_ledger
		self.queue = import_queue
		self.folder = Path(tempfile.mkdtemp())
		self.key = f"queue-{uuid.uuid4().hex[:8]}"
		self.original_folder = self.frappe.conf.get("datavault_import_artifacts_path")
		self.frappe.conf.datavault_import_artifacts_path = str(self.folder)
		self.original_user = self.frappe.session.user
		self.frappe.set_user("Administrator")
		self.cleanup = lambda: shutil.rmtree(self.folder, ignore_errors=True)
		self.addCleanup(self._tear_down)

	def _tear_down(self):
		self.cleanup()
		for email in self.frappe.get_all(
			"Datavault Entry",
			filters={"email_address": ("like", f"%{self.key}%")},
			pluck="name",
		):
			self.frappe.delete_doc("Datavault Entry", email, force=True, ignore_permissions=True)
		for name in self.frappe.get_all("Datavault Import Artifact", pluck="name"):
			self.frappe.delete_doc("Datavault Import Artifact", name, force=True, ignore_permissions=True)
		self.frappe.set_user(self.original_user)
		if self.original_folder is None:
			self.frappe.conf.pop("datavault_import_artifacts_path", None)
		else:
			self.frappe.conf.datavault_import_artifacts_path = self.original_folder

	def _artifact(self, name, emails):
		from datavault.tests.test_db_import import _write_artifact

		return _write_artifact(
			self.folder / name,
			[_email_row(index + 1, f"{self.key}-{email}@example.test") for index, email in enumerate(emails)],
		)

	def test_a_folder_import_records_the_file_and_the_rows(self):
		self._artifact("one.sqlite", ["one", "two"])
		report = self.queue.artifact_queue()
		self.assertEqual([row["file_name"] for row in report["sections"]["ready"]], ["one.sqlite"])
		result = self.queue.import_artifacts(background=0)
		self.assertEqual(result["count"], 1)
		self.assertEqual(
			len(self.frappe.get_all("Datavault Entry", filters={"email_address": ("like", f"%{self.key}%")})),
			2,
		)
		again = self.queue.artifact_queue()
		self.assertEqual(again["sections"]["ready"], [])
		self.assertEqual([row["state"] for row in again["sections"]["imported"]], ["Imported"])
		with self.assertRaises(self.frappe.ValidationError):
			self.queue.import_artifacts(background=0)

	def test_a_deleted_file_is_remembered_and_not_offered_again(self):
		self._artifact("gone.sqlite", ["one"])
		self.queue.import_artifacts(background=0)
		(self.folder / "gone.sqlite").unlink()
		report = self.queue.artifact_queue()
		self.assertEqual(report["sections"]["ready"], [])
		self.assertEqual([row["state"] for row in report["sections"]["missing"]], ["Missing"])

	def test_a_file_that_comes_back_is_still_imported(self):
		self._artifact("back.sqlite", ["one"])
		self.queue.import_artifacts(background=0)
		content = (self.folder / "back.sqlite").read_bytes()
		(self.folder / "back.sqlite").unlink()
		self.queue.artifact_queue()
		(self.folder / "back.sqlite").write_bytes(content)
		report = self.queue.artifact_queue()
		self.assertEqual(report["sections"]["ready"], [])
		self.assertEqual([row["state"] for row in report["sections"]["imported"]], ["Imported"])

	def test_forgetting_offers_the_file_again(self):
		self._artifact("forget.sqlite", ["one"])
		report = self.queue.artifact_queue()
		name = report["sections"]["ready"][0]["name"]
		self.queue.forget_artifact(name)
		self.assertEqual(len(self.queue.artifact_queue()["sections"]["ready"]), 1)

	def test_the_hourly_sweep_records_a_file_without_importing_it(self):
		from datavault import tasks

		self._artifact("sweep.sqlite", ["one"])
		self.frappe.conf.datavault_import_auto = 1
		try:
			report = tasks.hourly_artifact_sweep()
		finally:
			self.frappe.conf.pop("datavault_import_auto", None)
		self.assertEqual(report["level"], 1)
		self.assertEqual(
			[row["state"] for row in self.queue.artifact_queue(refresh=0)["sections"]["ready"]],
			["Discovered"],
		)


def _matches(row, filters):
	for field, condition in (filters or {}).items():
		value = row.get(field)
		if isinstance(condition, tuple) and condition and condition[0] == "in":
			if value not in condition[1]:
				return False
		elif value != condition:
			return False
	return True


if __name__ == "__main__":
	unittest.main()
