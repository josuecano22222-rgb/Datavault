"""Tests for the whole-database import.

The first class needs no bench: it stubs Frappe and exercises artifact reading,
batching, resume, dry run, failure isolation, conflict retry, and secret-safe
reporting against real SQLite files and the real row analysis.

The second class is the bench integration test for the same runner:

	bench --site <site> run-tests --app datavault --module datavault.tests.test_db_import
"""

from __future__ import annotations

import importlib
import itertools
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import types
import unittest

try:
	import frappe as _real_frappe
except ImportError:
	_real_frappe = None

from datavault.db_import_contract import ARTIFACT_COLUMNS, ARTIFACT_TABLE, ARTIFACT_VALUE_COLUMNS

_STUB_MODULES = (
	"frappe",
	"frappe.core",
	"frappe.core.doctype",
	"frappe.core.doctype.data_import",
	"frappe.core.doctype.data_import.importer",
	"frappe.core.doctype.data_import.import_provider",
	"datavault.api.security",
	"datavault.api.transactions",
	"datavault.db_import",
)

_FAILURE = "this-value-must-never-be-reported"


def _write_artifact(path, rows, *, table=ARTIFACT_TABLE, columns=ARTIFACT_COLUMNS, row_id_type="INTEGER"):
	"""Create a SQLite artifact shaped like ``datavault organize`` output."""

	declarations = ", ".join(
		f"row_id {row_id_type} PRIMARY KEY" if column == "row_id" else f'"{column}" TEXT'
		for column in columns
	)
	connection = sqlite3.connect(path)
	connection.execute(f"CREATE TABLE {table} ({declarations})")
	if rows and columns:
		names = ", ".join(f'"{column}"' for column in columns)
		placeholders = ", ".join("?" for _ in columns)
		connection.executemany(
			f"INSERT INTO {table} ({names}) VALUES ({placeholders})",
			[[row.get(column) for column in columns] for row in rows],
		)
	connection.commit()
	connection.close()
	return path


def _row(row_id, **values):
	row = dict.fromkeys(ARTIFACT_COLUMNS)
	row["row_id"] = row_id
	row.update(values)
	return row


def _email_row(row_id, *, email, password="secret", **values):
	return _row(
		row_id,
		type="EMAIL_PASSWORD",
		naming_series="DER-.####",
		email_address=email,
		password=password,
		**values,
	)


class _Dict(dict):
	"""Frappe's ``_dict``: item and attribute access over one mapping."""

	def __getattr__(self, key):
		try:
			return self[key]
		except KeyError:
			raise AttributeError(key) from None

	__setattr__ = dict.__setitem__


class _Callbacks:
	def __init__(self):
		self.pending = []

	def __len__(self):
		return len(self.pending)

	def add(self, callback):
		self.pending.append(callback)


class _Database:
	"""Minimal transaction double: savepoints, commits, and Frappe's write counter."""

	def __init__(self):
		self.transaction_writes = 0
		self.before_commit = _Callbacks()
		self.after_commit = _Callbacks()
		self.commits = 0
		self.rollbacks = []
		self.savepoints = []
		self.released = []
		self.entries = set()

	def savepoint(self, name):
		self.savepoints.append(name)

	def release_savepoint(self, name):
		self.released.append(name)

	def rollback(self, save_point=None):
		self.rollbacks.append(save_point)
		self.transaction_writes = 0

	def commit(self):
		self.commits += 1
		self.transaction_writes = 0

	def exists(self, doctype, name):
		return name in self.entries


class _Cache:
	def __init__(self):
		self.values = {}

	def get_value(self, key):
		return self.values.get(key)

	def set_value(self, key, value, **kwargs):
		self.values[key] = json.loads(json.dumps(value))


class _Clock:
	"""A clock that only advances when the module sleeps, so pacing is deterministic."""

	def __init__(self, now=1_700_000_000.0):
		self.now = now
		self.sleeps = []

	def time(self):
		return self.now

	def sleep(self, seconds):
		self.sleeps.append(seconds)
		self.now += seconds


class _Provider:
	"""Double for ``DatavaultEntryImportProvider`` that reuses the real row analysis."""

	def __init__(self, frappe_module, database):
		self.frappe = frappe_module
		self.db = database
		self.imported = []
		self.targets = {}
		self.duplicate_markers = set()
		# Rows whose value another lane is importing at the same time: the first
		# attempt loses the race, and the value exists by the second.
		self.flaky_duplicates = set()
		self.conflict_markers = set()
		self.conflicts = 0
		self.validated = 0
		self.hook = None

	def import_row(self, importer, doc):
		from datavault.import_utils import analyze_import_row

		self.imported.append((importer["import_type"], dict(doc)))
		analysis = analyze_import_row(dict(doc))
		if analysis.errors:
			raise self.frappe.ValidationError("; ".join(analysis.errors))
		if doc.get("username") in self.flaky_duplicates:
			self.flaky_duplicates.discard(doc.get("username"))
			raise self.frappe.DuplicateEntryError(
				f"Duplicate entry '{doc.get('password')}' for key 'username'"
			)
		if doc.get("username") in self.duplicate_markers:
			# The database quotes the stored value in this message.
			raise self.frappe.DuplicateEntryError(
				f"Duplicate entry '{doc.get('password')}' for key 'username'"
			)
		if doc.get("username") in self.conflict_markers and not self.conflicts:
			self.conflicts += 1
			raise self.frappe.QueryDeadlockError("Deadlock found when trying to get lock")
		self.db.transaction_writes += 1
		if self.hook:
			self.hook(doc)
		target = self.targets.get(doc.get("email_address"))
		if target:
			return _Dict(name=target["name"]), "Update"
		return _Dict(name=f"DER-{len(self.imported):04d}"), "Insert"

	def _find_target(self, doc, *, allow_missing):
		return self.targets.get(doc.get("email_address"))

	def validate(self, import_file):
		from datavault.import_utils import analyze_import_row

		self.validated += 1
		partial = import_file["import_type"] in (
			"Update Existing Records",
			"Insert or Update Records",
		)
		warnings = []
		columns = import_file["header"]["columns"]
		for row in import_file["data"]:
			mapping = {column["df"]["fieldname"]: row["data"][column["index"]] for column in columns}
			analysis = analyze_import_row(mapping, partial=partial)
			for message in [*analysis.errors, *analysis.notes]:
				warnings.append({"row": row["row_number"], "message": message, "type": "info"})
		return warnings


@unittest.skipIf(_real_frappe is not None, "isolated source-only database import stubs")
class _RunnerHarness(unittest.TestCase):
	"""Shared doubles: a stub Frappe, database, cache, queue sink, and artifact."""

	def setUp(self):
		self.old_modules = {name: sys.modules.get(name) for name in _STUB_MODULES}
		for name in _STUB_MODULES:
			sys.modules.pop(name, None)

		self.db = _Database()
		self.cache = _Cache()
		self.enqueued = []
		self.logs = []
		self.permitted = True
		self.hashes = itertools.count()

		frappe = types.ModuleType("frappe")
		frappe.ValidationError = type("ValidationError", (Exception,), {})
		frappe.PermissionError = type("PermissionError", (Exception,), {})
		frappe.NotFoundError = type("NotFoundError", (Exception,), {})
		frappe.QueryDeadlockError = type("QueryDeadlockError", (Exception,), {})
		frappe.DuplicateEntryError = type("DuplicateEntryError", (frappe.ValidationError,), {})
		frappe._dict = _Dict
		frappe.session = types.SimpleNamespace(user="tester@example.test")
		frappe.local = types.SimpleNamespace(message_log=[])
		frappe.whitelist = lambda *args, **kwargs: (lambda function: function)
		frappe.has_permission = lambda *args, **kwargs: self.permitted
		frappe.get_meta = lambda doctype: types.SimpleNamespace(allow_import=1)
		frappe.db = self.db
		frappe.cache = lambda: self.cache
		frappe.generate_hash = lambda length=10: f"{next(self.hashes):08d}"
		frappe.logger = lambda name: types.SimpleNamespace(
			warning=lambda message: self.logs.append(message),
			info=lambda message: self.logs.append(message),
			error=lambda message: self.logs.append(message),
		)
		frappe.enqueue = lambda method, **kwargs: self.enqueued.append((method, kwargs))

		def throw(message, exception=None):
			raise (exception or frappe.ValidationError)(str(message))

		frappe.throw = throw

		importer_module = types.ModuleType("frappe.core.doctype.data_import.importer")
		importer_module.ACTION_INSERT = "Insert"
		importer_module.ACTION_UPDATE = "Update"
		provider_module = types.ModuleType("frappe.core.doctype.data_import.import_provider")
		self.provider = _Provider(frappe, self.db)
		provider_module.get_import_provider = lambda doctype: self.provider

		modules = {
			"frappe": frappe,
			"frappe.core": types.ModuleType("frappe.core"),
			"frappe.core.doctype": types.ModuleType("frappe.core.doctype"),
			"frappe.core.doctype.data_import": types.ModuleType("frappe.core.doctype.data_import"),
			"frappe.core.doctype.data_import.importer": importer_module,
			"frappe.core.doctype.data_import.import_provider": provider_module,
		}
		for name, module in modules.items():
			module.__path__ = []
			sys.modules[name] = module
		frappe.core = modules["frappe.core"]
		frappe.core.doctype = modules["frappe.core.doctype"]
		frappe.core.doctype.data_import = modules["frappe.core.doctype.data_import"]
		frappe.core.doctype.data_import.importer = importer_module
		frappe.core.doctype.data_import.import_provider = provider_module

		self.frappe = frappe
		self.module = importlib.import_module("datavault.db_import")

		directory = tempfile.mkdtemp()
		self.addCleanup(shutil.rmtree, directory, True)
		self.artifact = os.path.join(directory, "artifact.sqlite")

	def tearDown(self):
		for name in _STUB_MODULES:
			sys.modules.pop(name, None)
			old = self.old_modules.get(name)
			if old is not None:
				sys.modules[name] = old

	def _artifact(self, name="second.sqlite"):
		"""A fresh artifact path beside the default one, for a second job in one test."""

		return os.path.join(os.path.dirname(self.artifact), name)

	def _queued_job(self, rows, path=None, **kwargs):
		"""Start a background job without running it, and return its id and worker args."""

		_write_artifact(path or self.artifact, rows)
		status = self.module.import_database(self.artifact, background=True, **kwargs)
		# ``queue`` and ``timeout`` are enqueue's own keywords, not the worker's.
		worker = {
			key: value for key, value in self.enqueued[-1][1].items() if key not in ("queue", "timeout")
		}
		return status["job_id"], worker

	def _rows(self, count, *, password="secret"):
		return [
			_email_row(row_id, email=f"user{row_id}@example.test", password=password)
			for row_id in range(1, count + 1)
		]

	def _use_clock(self, clock):
		"""Give the module a clock that advances when it sleeps, so pacing is testable."""

		original = self.module.time
		self.module.time = clock
		self.addCleanup(setattr, self.module, "time", original)


class DatabaseImportRunnerTests(_RunnerHarness):
	def test_summary_describes_the_artifact_without_values(self):
		_write_artifact(
			self.artifact,
			[_email_row(1, email="one@example.test"), _email_row(2, email="two@example.test")],
		)
		summary = self.module.artifact_summary(self.artifact)
		self.assertEqual(summary["table"], ARTIFACT_TABLE)
		self.assertEqual(summary["rows"], 2)
		self.assertEqual((summary["first_row_id"], summary["last_row_id"]), (1, 2))
		self.assertIn("entry_id", summary["columns"])
		self.assertNotIn("secret", json.dumps(summary))

	def test_reader_orders_by_row_id_and_resumes(self):
		_write_artifact(
			self.artifact,
			[
				_email_row(3, email="three@example.test"),
				_email_row(1, email="one@example.test"),
				_email_row(2, email="two@example.test"),
			],
		)
		self.assertEqual(
			[row["row_id"] for row in self.module.iter_artifact_rows(self.artifact, limit=2)], [1, 2]
		)
		self.assertEqual(
			[row["row_id"] for row in self.module.iter_artifact_rows(self.artifact, after_row_id=2)],
			[3],
		)

	def test_missing_table_is_rejected(self):
		_write_artifact(self.artifact, [], table="something_else")
		with self.assertRaises(self.module.ArtifactError) as raised:
			self.module.artifact_summary(self.artifact)
		self.assertIn(ARTIFACT_TABLE, str(raised.exception))

	def test_missing_column_is_rejected(self):
		columns = tuple(column for column in ARTIFACT_COLUMNS if column != "entry_id")
		_write_artifact(self.artifact, [], columns=columns)
		with self.assertRaises(self.module.ArtifactError) as raised:
			list(self.module.iter_artifact_rows(self.artifact))
		self.assertIn("entry_id", str(raised.exception))

	def test_text_row_id_is_rejected(self):
		# A text ordering key would sort "10" before "9" and break resume.
		_write_artifact(self.artifact, [], row_id_type="TEXT")
		with self.assertRaises(self.module.ArtifactError) as raised:
			self.module.artifact_summary(self.artifact)
		self.assertIn("row_id", str(raised.exception))

	def test_missing_file_is_rejected(self):
		with self.assertRaises(self.module.ArtifactError):
			self.module.import_database(os.path.join(os.path.dirname(self.artifact), "gone.sqlite"))

	def test_a_quoted_path_names_the_file_it_quotes(self):
		# A path pasted from a shell command or a JSON snippet arrives with its quotes. Resolving
		# them literally made an absolute path relative and reported a file that exists as missing:
		# `sites/"/home/frappe/artifacts/import.sqlite"`.
		with tempfile.TemporaryDirectory() as folder:
			artifact = os.path.join(folder, "artifact.sqlite")
			with open(artifact, "w", encoding="utf-8") as handle:
				handle.write("")
			for wrapped in (f'"{artifact}"', f"'{artifact}'", f'  "{artifact}"  '):
				with self.subTest(path=wrapped[-8:]):
					self.assertEqual(self.module._source_path(wrapped), artifact)

			with self.assertRaises(self.module.ArtifactError) as raised:
				self.module._source_path(folder)
			self.assertIn("directory", str(raised.exception))

	def test_import_creates_every_row_and_commits_once_per_batch(self):
		_write_artifact(
			self.artifact, [_email_row(row_id, email=f"user{row_id}@example.test") for row_id in range(1, 6)]
		)
		result = self.module.import_database(self.artifact, batch_size=2)
		self.assertEqual(result["state"], "completed")
		self.assertEqual((result["created"], result["updated"], result["failed"]), (5, 0, 0))
		self.assertEqual((result["total"], result["processed"], result["last_row_id"]), (5, 5, 5))
		self.assertEqual(result["created"] + result["updated"] + result["failed"], result["processed"])
		self.assertEqual(self.db.commits, 3)
		self.assertEqual(len(self.provider.imported), 5)
		self.assertEqual(self.provider.imported[0][0], self.module.INSERT)

	def test_bad_row_does_not_stop_the_batch(self):
		_write_artifact(
			self.artifact,
			[
				_email_row(1, email="one@example.test"),
				_email_row(2, email="two@example.test", password=""),
				_email_row(3, email="three@example.test"),
			],
		)
		result = self.module.import_database(self.artifact)
		self.assertEqual((result["created"], result["failed"]), (2, 1))
		self.assertEqual(result["state"], "completed_with_errors")
		self.assertEqual(result["failures"][0]["row_id"], 2)
		self.assertIn("Password", result["failures"][0]["error"])
		self.assertEqual(self.db.commits, 1)
		# Every row is accounted for exactly once.
		self.assertEqual(result["created"] + result["updated"] + result["failed"], result["processed"])

	def test_dry_run_writes_nothing(self):
		_write_artifact(
			self.artifact,
			[
				_email_row(1, email="one@example.test"),
				_email_row(2, email="two@example.test", password=""),
			],
		)
		result = self.module.import_database(self.artifact, dry_run=True)
		self.assertTrue(result["dry_run"])
		self.assertEqual((result["created"], result["updated"], result["failed"]), (1, 0, 1))
		self.assertEqual(self.provider.imported, [])
		self.assertEqual(self.db.commits, 0)
		self.assertEqual(self.db.savepoints, [])
		self.assertEqual(self.db.transaction_writes, 0)
		self.assertGreaterEqual(result["validation"]["warnings"], 1)
		self.assertEqual(self.provider.validated, 1)

	def test_dry_run_reports_an_update_without_writing(self):
		self.provider.targets["taken@example.test"] = {
			"name": "DER-0001",
			"type": "EMAIL_PASSWORD",
			"stored_fields": {"email_address", "password"},
		}
		_write_artifact(self.artifact, [_email_row(1, email="taken@example.test", entry_id="DER-0001")])
		result = self.module.import_database(self.artifact, import_type="upsert", dry_run=True)
		self.assertEqual((result["created"], result["updated"], result["failed"]), (0, 1, 0))
		self.assertEqual(self.provider.imported, [])
		self.assertEqual(self.db.commits, 0)

	def test_resume_skips_finished_rows(self):
		_write_artifact(
			self.artifact, [_email_row(row_id, email=f"user{row_id}@example.test") for row_id in range(1, 6)]
		)
		first = self.module.import_database(self.artifact, limit=2)
		second = self.module.import_database(self.artifact, start_after=first["last_row_id"])
		self.assertEqual((first["created"], first["processed"]), (2, 2))
		self.assertEqual((second["created"], second["processed"]), (3, 3))
		self.assertEqual(
			sorted(row["row_id"] for row in self.module.iter_artifact_rows(self.artifact)),
			[1, 2, 3, 4, 5],
		)

	def test_upsert_reuses_the_entry_id_and_never_duplicates(self):
		self.provider.targets["taken@example.test"] = {
			"name": "DER-0001",
			"type": "EMAIL_PASSWORD",
			"stored_fields": {"email_address", "password"},
		}
		_write_artifact(self.artifact, [_email_row(1, email="taken@example.test", entry_id="DER-0001")])
		result = self.module.import_database(self.artifact, import_type="upsert")
		self.assertEqual((result["created"], result["updated"]), (0, 1))
		self.assertEqual(self.provider.imported[0][1]["entry_name"], "DER-0001")

	def test_duplicate_entry_text_is_never_reported(self):
		self.provider.duplicate_markers = {"duplicate-user"}
		_write_artifact(
			self.artifact,
			[
				_row(
					1,
					type="USERNAME_PASSWORD",
					username="duplicate-user",
					password=_FAILURE,
				)
			],
		)
		result = self.module.import_database(self.artifact)
		self.assertEqual(result["failed"], 1)
		self.assertEqual(result["failures"][0]["error"], "DuplicateEntryError")
		self.assertNotIn(_FAILURE, json.dumps(result))
		self.assertNotIn(_FAILURE, json.dumps(self.logs))

	def test_validation_message_is_reported_without_the_value(self):
		_write_artifact(
			self.artifact,
			[
				_row(
					1,
					type="EMAIL_PASSWORD_IP",
					email_address="user@example.test",
					password="secret",
					ipv4_or_ipv6="999.999.999.999",
				)
			],
		)
		result = self.module.import_database(self.artifact)
		self.assertEqual(result["failed"], 1)
		self.assertIn("IPv4", result["failures"][0]["error"])
		self.assertNotIn("999.999.999.999", json.dumps(result))

	def test_concurrent_transaction_is_retried(self):
		self.provider.conflict_markers = {"contended"}
		_write_artifact(
			self.artifact,
			[
				_row(1, type="USERNAME_PASSWORD", username="contended", password="secret"),
				_row(2, type="USERNAME_PASSWORD", username="quiet", password="secret"),
			],
		)
		result = self.module.import_database(self.artifact)
		self.assertEqual((result["created"], result["failed"]), (2, 0))
		self.assertIn(None, self.db.rollbacks)
		self.assertEqual(self.db.commits, 1)

	def test_failures_are_capped_but_the_total_is_kept(self):
		_write_artifact(
			self.artifact,
			[_email_row(row_id, email=f"user{row_id}@example.test", password="") for row_id in range(1, 206)],
		)
		result = self.module.import_database(self.artifact, batch_size=50)
		self.assertEqual(result["failed"], 205)
		self.assertEqual(len(result["failures"]), self.module.MAX_REPORTED_ROWS)
		self.assertEqual(result["processed"], 205)

	def test_import_requires_the_import_permission(self):
		_write_artifact(self.artifact, [_email_row(1, email="one@example.test")])
		self.permitted = False
		with self.assertRaises(self.frappe.PermissionError):
			self.module.import_database(self.artifact)
		self.assertEqual(self.db.commits, 0)

	def test_invalid_import_type_is_refused(self):
		_write_artifact(self.artifact, [_email_row(1, email="one@example.test")])
		with self.assertRaises(self.frappe.ValidationError):
			self.module.import_database(self.artifact, import_type="replace")

	def test_background_import_is_queued_on_the_long_queue(self):
		_write_artifact(self.artifact, [_email_row(1, email="one@example.test")])
		result = self.module.import_database(self.artifact, background=True)
		self.assertEqual(result["state"], "queued")
		self.assertEqual(self.provider.imported, [])
		method, kwargs = self.enqueued[0]
		self.assertEqual(method, "datavault.db_import.run_background")
		self.assertEqual(kwargs["queue"], "long")
		# A job whose row count is not known yet gets the floor of the budget, not a fixed twelve
		# hours that would have killed the real ten-hour import.
		self.assertEqual(kwargs["timeout"], self.module.job_timeout_seconds())
		self.assertNotIn("job_id", kwargs)
		self.assertEqual(kwargs["import_job_id"], result["job_id"])
		self.assertEqual(kwargs["user"], "tester@example.test")
		queued = self.cache.get_value(self.module._cache_key(result["job_id"]))
		self.assertEqual(queued["state"], "queued")

	def test_background_job_rejects_another_user(self):
		_write_artifact(self.artifact, [_email_row(1, email="one@example.test")])
		with self.assertRaises(self.frappe.PermissionError):
			self.module.run_background(self.artifact, user="someone@else.test")

	def test_background_job_records_a_safe_failure(self):
		missing = os.path.join(os.path.dirname(self.artifact), "gone.sqlite")
		with self.assertRaises(self.frappe.ValidationError):
			self.module.run_background(missing, import_job_id="job-1")
		status = self.cache.get_value(self.module._cache_key("job-1"))
		self.assertEqual(status["state"], "failed")
		self.assertIn("does not exist", status["error"])
		self.assertNotIn(_FAILURE, json.dumps(status))

	def test_unknown_job_status_is_not_found(self):
		with self.assertRaises(self.frappe.NotFoundError):
			self.module.get_database_import_status("unknown-job")

	def test_status_reports_progress_and_elapsed_time(self):
		_write_artifact(self.artifact, self._rows(4))
		result = self.module.import_database(self.artifact)
		status = self.module.get_database_import_status(result["job_id"])
		self.assertEqual(status["job_id"], result["job_id"])
		self.assertEqual(status["state"], "completed")
		self.assertEqual((status["processed"], status["total"], status["remaining"]), (4, 4, 0))
		self.assertEqual(status["percent"], 100.0)
		self.assertGreaterEqual(status["elapsed_seconds"], 0.0)
		self.assertGreaterEqual(status["rows_per_second"], 0.0)
		self.assertEqual(status["eta_seconds"], 0.0)
		self.assertFalse(status["is_stale"])
		self.assertEqual(status["started_at"] is not None, True)
		self.assertEqual(status["finished_at"] is not None, True)
		self.assertEqual(status["failures"], [])

	def test_inline_run_is_listed_for_the_desk_page(self):
		_write_artifact(self.artifact, self._rows(2))
		first = self.module.import_database(self.artifact)
		second = self.module.import_database(self.artifact)
		jobs = self.module.list_database_import_jobs()
		self.assertEqual([job["job_id"] for job in jobs], [second["job_id"], first["job_id"]])

	def test_pause_commits_the_rows_in_flight_and_resume_continues(self):
		job_id, kwargs = self._queued_job(self._rows(250), batch_size=100, import_type="upsert")
		self.provider.hook = lambda doc: self.module._set_control(job_id, pause=True)
		paused = self.module.run_background(**kwargs)
		self.assertEqual(paused["state"], "paused")
		self.assertEqual((paused["processed"], paused["created"]), (100, 100))
		self.assertEqual(paused["last_row_id"], 100)
		self.assertEqual(self.db.commits, 1)
		self.assertGreaterEqual(paused["paused_at"] is not None, True)
		self.assertFalse(paused["pause_requested"])

		self.provider.hook = None
		resumed = self.module.resume_database_import(job_id, background=False)
		self.assertEqual(resumed["state"], "completed")
		self.assertEqual((resumed["processed"], resumed["created"]), (250, 250))
		self.assertEqual(resumed["last_row_id"], 250)
		# One commit for the paused batch, two for the resumed batches.
		self.assertEqual(self.db.commits, 3)
		self.assertEqual(resumed["total"], 250)

	def test_elapsed_time_excludes_the_pause(self):
		job_id, kwargs = self._queued_job(self._rows(120), batch_size=100)
		self.provider.hook = lambda doc: self.module._set_control(job_id, pause=True)
		paused = self.module.run_background(**kwargs)
		self.assertEqual(paused["state"], "paused")
		before = paused["elapsed_seconds"]
		self.provider.hook = None
		resumed = self.module.resume_database_import(job_id, background=False)
		# Both sessions contribute, and the resumed run keeps the first one's clock.
		self.assertGreaterEqual(resumed["elapsed_seconds"], before)
		self.assertEqual(resumed["started_at"], paused["started_at"])

	def test_cancel_stops_the_run_and_refuses_resume(self):
		job_id, kwargs = self._queued_job(self._rows(250), batch_size=100)
		self.provider.hook = lambda doc: self.module._set_control(job_id, cancel=True)
		cancelled = self.module.run_background(**kwargs)
		self.assertEqual(cancelled["state"], "cancelled")
		self.assertEqual(cancelled["processed"], 100)
		self.assertEqual(self.db.commits, 1)
		with self.assertRaises(self.frappe.ValidationError):
			self.module.resume_database_import(job_id, background=False)

	def test_cancel_before_the_worker_starts_marks_the_job_cancelled(self):
		job_id, kwargs = self._queued_job(self._rows(3))
		cancelled = self.module.cancel_database_import(job_id)
		self.assertEqual(cancelled["state"], "cancelled")
		self.assertEqual(cancelled["processed"], 0)
		self.assertEqual(self.db.commits, 0)
		# The worker that was queued before the cancel must not import anything.
		late = self.module.run_background(**kwargs)
		self.assertEqual(late["state"], "cancelled")
		self.assertEqual((late["processed"], late["created"]), (0, 0))
		self.assertEqual(self.db.commits, 0)

	def test_pause_before_the_worker_starts_parks_the_job(self):
		job_id, kwargs = self._queued_job(self._rows(3))
		paused = self.module.pause_database_import(job_id)
		self.assertEqual(paused["state"], "paused")
		# The worker that arrives later still sees the request and stops at once.
		stopped = self.module.run_background(**kwargs)
		self.assertEqual(stopped["state"], "paused")
		self.assertEqual(stopped["processed"], 0)
		self.assertEqual(self.db.commits, 0)

	def test_a_row_limited_job_keeps_its_cap_across_two_pauses(self):
		job_id, kwargs = self._queued_job(self._rows(10), batch_size=2, limit=6)
		# Every session pauses after its first batch, so the cap is exercised three times.
		self.provider.hook = lambda doc: self.module._set_control(job_id, pause=True)
		first = self.module.run_background(**kwargs)
		self.assertEqual((first["state"], first["processed"], first["row_limit"]), ("paused", 2, 6))
		second = self.module.resume_database_import(job_id, background=False)
		self.assertEqual((second["state"], second["processed"], second["row_limit"]), ("paused", 4, 6))

		self.provider.hook = None
		third = self.module.resume_database_import(job_id, background=False)
		# Two of the six rows were still owed; the cap did not shrink on the resumes.
		self.assertEqual((third["state"], third["processed"], third["created"]), ("completed", 6, 6))
		self.assertEqual(self.db.commits, 3)
		with self.assertRaises(self.frappe.ValidationError):
			self.module.resume_database_import(job_id, background=False)

	def test_resume_refuses_a_finished_import(self):
		_write_artifact(self.artifact, self._rows(2))
		result = self.module.import_database(self.artifact)
		with self.assertRaises(self.frappe.ValidationError):
			self.module.resume_database_import(result["job_id"], background=False)

	def test_pacing_holds_the_rate_and_clears(self):
		clock = _Clock()
		self._use_clock(clock)
		job_id, kwargs = self._queued_job(self._rows(250), batch_size=500, rows_per_second=50)
		result = self.module.run_background(**kwargs)
		self.assertEqual(result["state"], "completed")
		# Pacing turns every checkpoint into a commit, so the rate stays smooth.
		self.assertEqual(self.db.commits, 3)
		self.assertAlmostEqual(sum(clock.sleeps), 5.0, delta=0.5)
		self.assertTrue(all(0 < seconds <= self.module.PACING_SLICE_SECONDS for seconds in clock.sleeps))
		# A finished job takes no more pacing, but a queued one still does.
		with self.assertRaises(self.frappe.ValidationError):
			self.module.set_database_import_pacing(job_id, 0)
		idle, _kwargs = self._queued_job(self._rows(2), path=self._artifact("idle.sqlite"))
		self.assertEqual(self.module.set_database_import_pacing(idle, 25)["target_rows_per_second"], 25)
		self.assertEqual(self.module.set_database_import_pacing(idle, 0)["target_rows_per_second"], 0)

	def test_the_artifact_error_says_when_the_file_is_busy(self):
		busy = self.module._artifact_error(sqlite3.OperationalError("database is locked"))
		self.assertIn("locked", str(busy))
		broken = self.module._artifact_error(sqlite3.DatabaseError("file is not a database"))
		self.assertIn("not a readable SQLite database", str(broken))

	def test_pacing_is_refused_on_a_finished_job(self):
		_write_artifact(self.artifact, self._rows(2))
		result = self.module.import_database(self.artifact)
		with self.assertRaises(self.frappe.ValidationError):
			self.module.set_database_import_pacing(result["job_id"], 5)
		job_id, _kwargs = self._queued_job(self._rows(2), path=self._artifact("queued.sqlite"))
		self.assertEqual(self.module.set_database_import_pacing(job_id, 5)["target_rows_per_second"], 5)

	def test_pacing_validation_and_pause_while_waiting(self):
		job_id, _kwargs = self._queued_job(self._rows(2))
		status = self.module._require_status(job_id)
		status["active_since"] = self.module.time.time()
		self.assertEqual(self.module._pace_and_check(job_id, status, 100), "run")
		self.module._set_control(job_id, rows_per_second=1)
		self.module._set_control(job_id, pause=True)
		self.assertEqual(self.module._pace_and_check(job_id, status, 100), "pause")
		for value in (-1, 100000):
			with self.assertRaises(self.frappe.ValidationError):
				self.module.set_database_import_pacing(job_id, value)
		with self.assertRaises(self.frappe.ValidationError):
			self.module.set_database_import_pacing(job_id, "fast")

	def test_failure_reasons_count_every_failed_row(self):
		rows = self._rows(250, password="")
		_write_artifact(self.artifact, rows)
		result = self.module.import_database(self.artifact, batch_size=300)
		self.assertEqual((result["failed"], len(result["failures"])), (250, 200))
		reasons = result["failure_reasons"]
		self.assertEqual(len(reasons), 1)
		self.assertEqual(reasons[0]["count"], 250)
		self.assertIn("Password", reasons[0]["reason"])

	def test_failure_reasons_are_capped_and_bucket_the_rest(self):
		status = self.module._new_status(None, "/tmp/a.sqlite", self.module.INSERT, False, 0)
		# 25 distinct reasons, the commonest last: 20 are kept, 5 fall into the bucket.
		for index in range(25):
			self.module._record_failures(status, [], {f"reason {index:02d}": index + 1})
		reasons = self.module._status_snapshot(None, status)["failure_reasons"]
		self.assertEqual(len(reasons), 21)
		self.assertEqual(reasons[0], {"reason": self.module.OTHER_REASON, "count": 115})
		kept = {entry["reason"] for entry in reasons}
		self.assertIn("reason 00", kept)
		self.assertIn("reason 19", kept)
		self.assertNotIn("reason 20", kept)

	def test_failure_reasons_add_up_across_a_pause(self):
		# Every second row has no password, so each batch both imports and fails rows.
		rows = [
			_email_row(
				row_id, email=f"user{row_id}@example.test", password="" if row_id % 2 == 0 else "secret"
			)
			for row_id in range(1, 121)
		]
		job_id, kwargs = self._queued_job(rows, batch_size=100)
		self.provider.hook = lambda doc: self.module._set_control(job_id, pause=True)
		paused = self.module.run_background(**kwargs)
		self.assertEqual((paused["state"], paused["processed"], paused["failed"]), ("paused", 100, 50))
		self.assertEqual(paused["failure_reasons"][0]["count"], 50)
		self.provider.hook = None
		resumed = self.module.resume_database_import(job_id, background=False)
		self.assertEqual(
			(resumed["state"], resumed["processed"], resumed["failed"]), ("completed_with_errors", 120, 60)
		)
		# The counts belong to the job, not to the session that saw the failure.
		self.assertEqual(resumed["failure_reasons"][0]["count"], 60)

	def _thread_support(self):
		"""Give the stub the three calls a lane needs before it can open a connection."""

		def init(**_kwargs):
			return None

		def connect(**_kwargs):
			return None

		def destroy():
			return None

		self.frappe.init = init
		self.frappe.connect = connect
		self.frappe.destroy = destroy
		self.addCleanup(
			lambda: [
				delattr(self.frappe, name)
				for name in ("init", "connect", "destroy")
				if hasattr(self.frappe, name)
			]
		)

	def test_threaded_lanes_import_every_row_once(self):
		self._thread_support()
		_write_artifact(self.artifact, self._rows(200))
		result = self.module.import_database(self.artifact, batch_size=20, worker_lanes=4)
		self.assertEqual(result["state"], "completed")
		self.assertEqual((result["processed"], result["created"]), (200, 200))
		self.assertEqual(len(result["lanes"]), 4)
		self.assertEqual([lane["state"] for lane in result["lanes"]], ["done"] * 4)
		self.assertEqual(sum(lane["processed"] for lane in result["lanes"]), 200)
		imported = [doc["email_address"] for _action, doc in self.provider.imported]
		self.assertEqual(len(imported), 200)
		self.assertEqual(len(set(imported)), 200)
		# The lanes are joined before the job is finished, so none is left behind.
		self.assertFalse(
			[thread for thread in threading.enumerate() if thread.name.startswith("datavault-import-")]
		)

	def _named_rows(self, count, *, shared=None):
		"""Username rows with a value of their own, and one two lanes will both write."""

		rows = [
			_row(row_id, type="USERNAME_PASSWORD", username=f"name{row_id}", password="secret")
			for row_id in range(1, count + 1)
		]
		if shared is not None:
			rows[shared]["username"] = "shared-value"
		return rows

	def test_a_row_that_loses_a_race_for_a_shared_value_is_retried(self):
		_write_artifact(self.artifact, self._named_rows(3, shared=1))
		self.provider.flaky_duplicates.add("shared-value")
		result = self.module.import_database(self.artifact, import_type="upsert")
		self.assertEqual((result["state"], result["created"], result["failed"]), ("completed", 3, 0))
		# The lost race cost one extra attempt, not a failed row.
		self.assertEqual(len(self.provider.imported), 4)
		self.assertNotIn("secret", json.dumps(result))

	def test_an_insert_import_is_not_rescued_by_the_retry(self):
		_write_artifact(self.artifact, self._named_rows(2, shared=0))
		self.provider.flaky_duplicates.add("shared-value")
		result = self.module.import_database(self.artifact, import_type="insert")
		# An insert must still refuse a row that already exists; no second attempt.
		self.assertEqual((result["created"], result["failed"]), (1, 1))
		self.assertEqual(len(self.provider.imported), 2)

	def test_lanes_cover_every_row_exactly_once(self):
		_write_artifact(self.artifact, self._rows(500))
		with sqlite3.connect(self.artifact) as connection:
			shards = self.module._plan_shards(connection, 0, 0, None, 4)
		self.assertEqual([shard["index"] for shard in shards], [0, 1, 2, 3])
		# Contiguous and closed at the top: one lane ends where the next begins.
		for first, second in itertools.pairwise(shards):
			self.assertEqual(first["end_row_id"], second["first_row_id"])
		self.assertIsNone(shards[-1]["end_row_id"])
		self.assertEqual(sum(shard["rows"] for shard in shards), 500)
		self.assertTrue(all(shard["rows"] > 0 for shard in shards))
		covered = []
		for shard in shards:
			covered.extend(range(shard["first_row_id"] + 1, (shard["end_row_id"] or 500) + 1))
		self.assertEqual(covered, list(range(1, 501)))

	def test_a_row_limit_stops_every_lane_at_the_cap(self):
		_write_artifact(self.artifact, self._rows(500))
		result = self.module.import_database(self.artifact, batch_size=20, limit=100, worker_lanes=3)
		self.assertEqual(result["state"], "completed")
		self.assertEqual((result["total"], result["processed"], result["created"]), (100, 100, 100))
		self.assertLessEqual(result["last_row_id"], 100)
		self.assertEqual(len(self.provider.imported), 100)

	def test_a_retry_list_is_split_between_the_lanes_too(self):
		row_ids = list(range(10, 110))
		with sqlite3.connect(self.artifact) as connection:
			shards = self.module._plan_shards(connection, 0, 0, row_ids, 3)
		self.assertEqual(len(shards), 3)
		split = [row_id for shard in shards for row_id in shard["row_ids"]]
		self.assertEqual(split, row_ids)
		self.assertEqual(sum(shard["rows"] for shard in shards), 100)
		self.assertLessEqual(
			max(shard["rows"] for shard in shards) - min(shard["rows"] for shard in shards), 1
		)

	def test_lanes_import_every_row_once_and_report_each_lane(self):
		_write_artifact(self.artifact, self._rows(300))
		result = self.module.import_database(self.artifact, batch_size=50, worker_lanes=3)
		self.assertEqual(result["state"], "completed")
		self.assertEqual((result["total"], result["processed"], result["created"]), (300, 300, 300))
		self.assertEqual(result["worker_lanes"], 3)
		self.assertFalse(result["auto_lanes"])
		self.assertEqual([lane["index"] for lane in result["lanes"]], [0, 1, 2])
		self.assertEqual([lane["state"] for lane in result["lanes"]], ["done"] * 3)
		self.assertEqual(sum(lane["rows"] for lane in result["lanes"]), 300)
		self.assertEqual(sum(lane["processed"] for lane in result["lanes"]), 300)
		self.assertEqual(sum(lane["created"] for lane in result["lanes"]), 300)
		self.assertNotIn("shards", result)
		imported = [doc["email_address"] for _action, doc in self.provider.imported]
		self.assertEqual(len(imported), 300)
		self.assertEqual(len(set(imported)), 300)

	def test_auto_lanes_measure_the_server_and_say_so(self):
		_write_artifact(self.artifact, self._rows(20))
		result = self.module.import_database(self.artifact)
		self.assertTrue(result["auto_lanes"])
		self.assertGreaterEqual(result["worker_lanes"], 1)
		# The plan is what the server allows; the lane count is that, cut to what can
		# actually run here (this test has no threads to give a lane a connection).
		self.assertLessEqual(result["worker_lanes"], result["capacity"]["plan"]["lanes"])
		self.assertTrue(result["capacity"]["plan"]["reasons"])
		# A source run has no Frappe connection to give a thread, so there are no
		# slices: the rows are read and imported in order, one lane's worth.
		self.assertEqual(result["lanes"], [])

	def test_a_lane_job_pauses_and_resumes_without_repeating_a_row(self):
		job_id, kwargs = self._queued_job(self._rows(400), batch_size=25, worker_lanes=2)
		self.provider.hook = (
			lambda doc: self.module._set_control(job_id, pause=True)
			if len(self.provider.imported) >= 60
			else None
		)
		paused = self.module.run_background(**kwargs)
		self.assertEqual(paused["state"], "paused")
		self.assertGreater(paused["processed"], 0)
		self.assertLess(paused["processed"], 400)
		self.assertEqual(len(paused["lanes"]), 2)
		self.assertEqual(sum(lane["processed"] for lane in paused["lanes"]), paused["processed"])

		self.provider.hook = None
		resumed = self.module.resume_database_import(job_id, background=False)
		self.assertEqual(resumed["state"], "completed")
		self.assertEqual((resumed["processed"], resumed["created"]), (400, 400))
		imported = [doc["email_address"] for _action, doc in self.provider.imported]
		self.assertEqual(len(imported), 400)
		self.assertEqual(len(set(imported)), 400)

	def test_lanes_keep_their_slices_across_a_resume(self):
		job_id, kwargs = self._queued_job(self._rows(200), batch_size=25, worker_lanes=2)
		self.provider.hook = (
			lambda doc: self.module._set_control(job_id, pause=True)
			if len(self.provider.imported) >= 50
			else None
		)
		self.module.run_background(**kwargs)
		before = [dict(shard) for shard in self.cache.values[self.module._cache_key(job_id)]["shards"]]
		self.provider.hook = None
		self.module.resume_database_import(job_id, background=False)
		after = self.cache.values[self.module._cache_key(job_id)]["shards"]
		# Same slices, same boundaries: a resume continues each lane, it does not
		# re-cut the artifact under the rows already imported.
		self.assertEqual(
			[(shard["first_row_id"], shard["end_row_id"]) for shard in after],
			[(shard["first_row_id"], shard["end_row_id"]) for shard in before],
		)
		self.assertGreaterEqual(after[0]["last_row_id"] + after[1]["last_row_id"], 200)
		self.assertEqual([shard["state"] for shard in after], ["done", "done"])

	def test_lanes_are_refused_above_the_maximum(self):
		_write_artifact(self.artifact, self._rows(4))
		with self.assertRaises(self.frappe.ValidationError):
			self.module.import_database(self.artifact, worker_lanes=self.module.import_capacity.MAX_LANES + 1)

	def test_lanes_cannot_be_changed_while_the_import_runs(self):
		job_id, kwargs = self._queued_job(self._rows(50), batch_size=10)
		refusals = []

		def hook(doc):
			if len(self.provider.imported) > 1:
				return
			try:
				self.module.set_database_import_lanes(job_id, 4)
			except Exception as exc:
				refusals.append(exc)

		self.provider.hook = hook
		self.module.run_background(**kwargs)
		self.assertEqual(len(refusals), 1)
		self.assertIn("Pause", str(refusals[0]))

	def test_lanes_can_be_set_on_a_paused_job(self):
		job_id, _worker = self._queued_job(self._rows(120), batch_size=10)
		self.module.pause_database_import(job_id)
		chosen = self.module.set_database_import_lanes(job_id, 3)
		self.assertEqual(
			(chosen["state"], chosen["worker_lanes"], chosen["auto_lanes"]), ("paused", 3, False)
		)
		back_to_auto = self.module.set_database_import_lanes(job_id, 0)
		self.assertTrue(back_to_auto["auto_lanes"])

	def test_capacity_reports_a_plan_with_its_reasons(self):
		capacity = self.module.get_database_import_capacity()
		plan = capacity["plan"]
		self.assertGreaterEqual(plan["lanes"], 1)
		self.assertLessEqual(plan["lanes"], self.module.import_capacity.MAX_LANES)
		self.assertTrue(plan["reasons"])
		self.assertTrue(all(limit["reason"] for limit in plan["limits"]))
		smallest = min(plan["limits"], key=lambda limit: limit["lanes"])
		self.assertEqual(plan["binding"], smallest["name"])
		self.assertEqual(plan["suggested"], smallest["lanes"])

	def test_retry_imports_only_the_failed_rows(self):
		rows = self._rows(4)
		rows[1]["password"] = ""
		rows[3]["password"] = ""
		_write_artifact(self.artifact, rows)
		first = self.module.import_database(self.artifact)
		self.assertEqual((first["created"], first["failed"]), (2, 2))
		self.assertEqual(first["retryable_failures"], 2)
		self.assertNotIn("failed_row_ids", first)

		self.provider.imported = []
		retry = self.module.retry_failed_database_import(first["job_id"], background=False)
		self.assertEqual(retry["retry_of"], first["job_id"])
		self.assertEqual(retry["row_filter_count"], 2)
		self.assertEqual(retry["total"], 2)
		self.assertEqual(retry["failed"], 2)
		self.assertEqual(
			[row["row_id"] for row in self.module.iter_artifact_rows(self.artifact, limit=2)], [1, 2]
		)
		self.assertEqual(len(self.provider.imported), 2)

	def test_retry_refuses_when_nothing_failed(self):
		_write_artifact(self.artifact, self._rows(2))
		result = self.module.import_database(self.artifact)
		with self.assertRaises(self.frappe.ValidationError):
			self.module.retry_failed_database_import(result["job_id"], background=False)

	def test_the_worker_budget_follows_the_rows(self):
		# A fixed twelve hours killed a real 1.2-million-row import at 74% after ten hours.
		self.assertEqual(self.module.job_timeout_seconds(), self.module.MIN_JOB_TIMEOUT_SECONDS)
		# Six times the time those rows take at the slowest rate a real server has shown.
		self.assertEqual(self.module.job_timeout_seconds(200_000), int(200_000 / 24 * 6))
		self.assertEqual(self.module.job_timeout_seconds(10**12), self.module.MAX_JOB_TIMEOUT_SECONDS)
		# The real artifact that died at 74% had 1.2 million rows and ten hours of work.
		self.assertEqual(self.module.job_timeout_seconds(1_203_022), 2 * 24 * 60 * 60)

	def test_a_batch_takes_one_savepoint_name_and_never_releases_it(self):
		_write_artifact(self.artifact, self._rows(3))
		self.module.import_database(self.artifact, batch_size=3)
		self.assertEqual(len(set(self.db.savepoints)), 1, "one savepoint, re-taken for each row")
		self.assertEqual(self.db.released, [], "the commit at the end of the batch frees them all")

	def test_a_slice_whose_connection_fails_is_retried_and_the_job_finishes(self):
		self._thread_support()
		_write_artifact(self.artifact, self._rows(80))
		commit = self.db.commit
		failures = {"left": 1}

		def flaky_commit():
			if failures["left"]:
				failures["left"] -= 1
				raise ConnectionError("the database connection went away")
			commit()

		self.db.commit = flaky_commit
		result = self.module.import_database(self.artifact, batch_size=10, worker_lanes=2)
		self.assertEqual(result["state"], "completed")
		self.assertEqual((result["processed"], result["created"]), (80, 80))
		self.assertTrue(
			any("restarted from row" in line for line in self.logs),
			"the restart is in the log rather than hidden",
		)

	def test_a_slice_that_keeps_failing_fails_the_job_and_names_its_rows(self):
		self._thread_support()
		_write_artifact(self.artifact, self._rows(40))

		def dead_commit():
			raise ConnectionError("the database connection went away")

		self.db.commit = dead_commit
		with self.assertRaises(self.frappe.ValidationError) as caught:
			self.module.import_database(self.artifact, batch_size=10, worker_lanes=2)
		message = str(caught.exception)
		self.assertIn("slices unfinished", message)
		self.assertIn("resuming the job continues", message)
		job_id = list(self.cache.values)
		statuses = [self.cache.values[key] for key in job_id if key.endswith(":status")]
		self.assertEqual(statuses[-1]["state"], "failed")
		self.assertEqual(
			[shard["state"] for shard in statuses[-1]["shards"]],
			["failed", "failed"],
			"no slice is left looking busy forever",
		)

	def test_a_job_that_runs_out_of_time_hands_over_to_a_fresh_worker(self):
		clock = _Clock()
		self._use_clock(clock)
		_write_artifact(self.artifact, self._rows(60))
		self.module.job_timeout_seconds = lambda rows=0: 60
		self.addCleanup(delattr, self.module, "job_timeout_seconds")
		# The first batch takes longer than the whole budget: the job must hand over, not die.
		self.provider.hook = lambda doc: setattr(clock, "now", clock.now + 600)
		status = self.module.import_database(self.artifact, batch_size=10)
		self.assertEqual(status["state"], "paused")
		self.assertEqual(status["handovers"], 1)
		method, kwargs = self.enqueued[-1]
		self.assertEqual(method, "datavault.db_import.run_background")
		self.assertEqual(kwargs["import_job_id"], status["job_id"])
		self.assertEqual(kwargs["start_after"], status["last_row_id"])
		# The continuation is queued with its own budget, which the test shrank to a minute.
		self.assertEqual(kwargs["timeout"], 60)

	def test_a_handed_over_job_finishes_on_the_next_worker(self):
		clock = _Clock()
		self._use_clock(clock)
		_write_artifact(self.artifact, self._rows(40))
		self.module.job_timeout_seconds = lambda rows=0: 60
		self.addCleanup(delattr, self.module, "job_timeout_seconds")
		advanced = {"done": False}

		def hook(doc):
			if not advanced["done"]:
				advanced["done"] = True
				clock.now += 600

		self.provider.hook = hook
		first = self.module.import_database(self.artifact, batch_size=10)
		self.assertEqual(first["state"], "paused")
		worker = {
			key: value for key, value in self.enqueued[-1][1].items() if key not in ("queue", "timeout")
		}
		second = self.module.run_background(**worker)
		self.assertEqual(second["state"], "completed")
		self.assertEqual((second["processed"], second["created"]), (40, 40))
		emails = [doc["email_address"] for _action, doc in self.provider.imported]
		self.assertEqual(len(emails), len(set(emails)), "the hand-over repeated no row")

	def test_a_running_job_without_a_heartbeat_is_stale(self):
		path = _write_artifact(self.artifact, self._rows(1))
		job_id, status = self.module._new_job(path, self.module.INSERT, False, 0, 100, 0)
		status["state"] = "running"
		status["active_since"] = self.module.time.time() - 600
		status["updated_at"] = int(self.module.time.time()) - 600
		self.cache.values[self.module._cache_key(job_id)] = status
		snapshot = self.module.get_database_import_status(job_id)
		self.assertTrue(snapshot["is_stale"])
		self.module._beat(job_id)
		self.assertFalse(self.module.get_database_import_status(job_id)["is_stale"])

	def _running_without_a_worker(self, rows=20):
		"""A job whose worker was killed: it says running and nothing has beaten for ten minutes."""

		job_id, kwargs = self._queued_job(self._rows(rows), batch_size=10, worker_lanes=2)
		self.module.run_background(**kwargs)
		status = self.cache.get_value(self.module._cache_key(job_id))
		status["state"] = "running"
		status["active_since"] = self.module.time.time() - 600
		status["updated_at"] = int(self.module.time.time()) - 600
		self.cache.values[self.module._cache_key(job_id)] = status
		self.cache.values.pop(self.module._cache_key(job_id, "heartbeat"), None)
		return job_id, status

	def test_a_job_whose_worker_vanished_can_be_resumed(self):
		job_id, _status = self._running_without_a_worker()
		self.assertTrue(self.module.get_database_import_status(job_id)["is_stale"])
		resumed = self.module.resume_database_import(job_id, background=True)
		self.assertEqual(resumed["state"], "queued")
		_method, kwargs = self.enqueued[-1]
		self.assertEqual(kwargs["import_job_id"], job_id)
		self.assertGreater(kwargs["start_after"], 0, "it continues from the last committed row")

	def test_a_live_job_still_refuses_a_second_resume(self):
		job_id, kwargs = self._queued_job(self._rows(4))
		self.module.run_background(**kwargs)
		status = self.cache.get_value(self.module._cache_key(job_id))
		status["state"] = "running"
		self.cache.values[self.module._cache_key(job_id)] = status
		self.module._beat(job_id)
		with self.assertRaises(self.frappe.ValidationError):
			self.module.resume_database_import(job_id)

	def test_a_job_whose_worker_vanished_is_cancelled_at_once(self):
		job_id, _status = self._running_without_a_worker()
		cancelled = self.module.cancel_database_import(job_id)
		self.assertEqual(cancelled["state"], "cancelled")

	def test_another_user_cannot_read_a_job(self):
		_write_artifact(self.artifact, self._rows(2))
		result = self.module.import_database(self.artifact)
		self.frappe.session.user = "someone@else.test"
		with self.assertRaises(self.frappe.NotFoundError):
			self.module.get_database_import_status(result["job_id"])
		self.assertEqual(self.module.list_database_import_jobs(), [])


#: The DDL ``datavault organize`` writes, copied from ``src/organize.rs``
#: (``SCHEMA_SQL``) in RussellTCrivello/record_parser. Keeping it verbatim is the
#: point: the reader must consume what the tool actually writes, not a tidy-up of it.
PRODUCER_DDL = """
CREATE TABLE frappe_import (
    row_id           INTEGER PRIMARY KEY,
    source_record_id INTEGER NOT NULL,
    source_path      TEXT    NOT NULL,
    source_line      INTEGER NOT NULL,
    entry_id         TEXT    NOT NULL DEFAULT '',
    naming_series    TEXT    NOT NULL DEFAULT '',
    type             TEXT    NOT NULL DEFAULT '',
    url_name         TEXT    NOT NULL DEFAULT '',
    domain_name      TEXT    NOT NULL DEFAULT '',
    email_address    TEXT    NOT NULL DEFAULT '',
    username         TEXT    NOT NULL DEFAULT '',
    phone            TEXT    NOT NULL DEFAULT '',
    password         TEXT    NOT NULL DEFAULT '',
    ipv4_or_ipv6     TEXT    NOT NULL DEFAULT '',
    unknown          TEXT    NOT NULL DEFAULT ''
);
CREATE TABLE import_skipped (
    skip_id          INTEGER PRIMARY KEY,
    source_record_id INTEGER NOT NULL,
    reason           TEXT    NOT NULL
);
CREATE TABLE organize_summary (
    key              TEXT PRIMARY KEY,
    value            TEXT NOT NULL
);
CREATE INDEX idx_frappe_import_source ON frappe_import(source_record_id, source_path, source_line);
"""

#: ``INSERT_ROW_SQL`` from the same file: entry_id and naming_series are always blank.
PRODUCER_INSERT = """
INSERT INTO frappe_import
    (source_record_id, source_path, source_line, entry_id, naming_series, type,
     url_name, domain_name, email_address, username, phone, password,
     ipv4_or_ipv6, unknown)
VALUES (?1, ?2, ?3, '', '', ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12)
"""


def _producer_row(record_id, line, **values):
	"""One row as the organizer plans it: a password plus an identifier, type derived."""

	row = dict.fromkeys(("type", *ARTIFACT_VALUE_COLUMNS), "")
	row.update(values)
	row["source_record_id"] = record_id
	row["source_path"] = "/vault/records/a.txt"
	row["source_line"] = line
	return row


def _write_producer_artifact(
	path,
	rows,
	*,
	skipped=(),
	summary=None,
	format_marker="frappe_import/1",
	with_audit_tables=True,
):
	"""Write an artifact exactly as ``datavault organize`` does, audit tables included."""

	ddl = PRODUCER_DDL
	if not with_audit_tables:
		ddl = ddl.split("CREATE TABLE import_skipped")[0]
	connection = sqlite3.connect(path)
	connection.executescript(ddl)
	order = ("type", *ARTIFACT_VALUE_COLUMNS)
	for row in rows:
		connection.execute(
			PRODUCER_INSERT,
			(
				row["source_record_id"],
				row["source_path"],
				row["source_line"],
				*(row.get(column) or "" for column in order),
			),
		)
	if with_audit_tables:
		for record_id, reason in skipped:
			connection.execute(
				"INSERT INTO import_skipped (source_record_id, reason) VALUES (?, ?)",
				(record_id, reason),
			)
		values = {
			"format": format_marker,
			"dry_run": "0",
			"records_read": str(len(rows) + len(skipped)),
			"records_organized": str(len(rows)),
			"records_skipped": str(len(skipped)),
			"rows_written": str(len(rows)),
			"rows_planned": str(len(rows)),
			"rows_capped": "0",
			"records_capped": "0",
			"values_pruned": "0",
			"record_limit_reached": "0",
			"max_expansions": "32",
			"type": "",
			"extra_as_unknown": "0",
			"skipped_missing_password": str(sum(1 for _, reason in skipped if reason == "missing_password")),
			"skipped_missing_identifier": str(
				sum(1 for _, reason in skipped if reason == "missing_identifier")
			),
			"rejected_value_too_long": "0",
			"rejected_value_unstorable": "0",
			"rejected_value_invalid_ip": "0",
		}
		values.update(summary or {})
		connection.executemany(
			"INSERT INTO organize_summary (key, value) VALUES (?, ?)", list(values.items())
		)
	connection.commit()
	connection.close()
	return path


class ProducerArtifactTests(_RunnerHarness):
	"""Read what ``record_parser``'s ``datavault organize`` really writes.

	The DDL and the insert statement are copied from the tool's own ``src/organize.rs``,
	so a drift in its output fails here before a bench site is involved.
	"""

	def rows(self):
		return [
			_producer_row(
				7,
				12,
				type="EMAIL_PASSWORD",
				email_address="user@example.test",
				password="  secret  ",
			),
			_producer_row(
				8,
				13,
				url_name="https://example.test/login",
				domain_name="example.test",
				username="user",
				password="pw",
				ipv4_or_ipv6="192.0.2.7",
			),
		]

	def test_the_artifact_columns_match_the_organizer(self):
		path = _write_producer_artifact(self.artifact, self.rows())
		summary = self.module.artifact_summary(path)
		self.assertEqual(summary["columns"], list(ARTIFACT_COLUMNS))
		self.assertEqual(summary["value_columns"], list(ARTIFACT_VALUE_COLUMNS))
		self.assertEqual((summary["rows"], summary["first_row_id"], summary["last_row_id"]), (2, 1, 2))
		self.assertEqual(summary["format"], "frappe_import/1")

	def test_the_organizer_summary_and_its_skips_are_reported(self):
		path = _write_producer_artifact(
			self.artifact,
			self.rows(),
			skipped=[(9, "missing_password"), (10, "missing_identifier"), (11, "missing_password")],
		)
		summary = self.module.artifact_summary(path)
		self.assertEqual(summary["summary"]["rows_written"], 2)
		self.assertEqual(summary["summary"]["records_skipped"], 3)
		self.assertEqual(summary["summary"]["max_expansions"], 32)
		self.assertEqual(summary["skipped"]["total"], 3)
		self.assertEqual(summary["skipped"]["reasons"], {"missing_identifier": 1, "missing_password": 2})

	def test_an_artifact_without_the_audit_tables_is_still_read(self):
		path = _write_producer_artifact(self.artifact, self.rows(), with_audit_tables=False)
		summary = self.module.artifact_summary(path)
		self.assertEqual(summary["format"], "")
		self.assertEqual(summary["summary"], {})
		self.assertEqual(summary["skipped"], {"total": 0, "reasons": {}})
		result = self.module.import_database(path)
		self.assertEqual((result["created"], result["failed"]), (2, 0))

	def test_the_producer_rows_import_without_inventing_cells(self):
		path = _write_producer_artifact(self.artifact, self.rows())
		result = self.module.import_database(path, import_type="upsert")
		self.assertEqual((result["created"], result["failed"], result["processed"]), (2, 0, 2))
		self.assertEqual(self.db.commits, 1)
		first = self.provider.imported[0][1]
		# entry_id and naming_series are always blank in the artifact, so neither is sent.
		self.assertNotIn("entry_name", first)
		self.assertNotIn("naming_series", first)
		self.assertEqual((first["type"], first["email_address"]), ("EMAIL_PASSWORD", "user@example.test"))
		self.assertEqual(first["password"], "  secret  ")
		# A row without a derived type is imported by its populated fields instead.
		second = self.provider.imported[1][1]
		self.assertNotIn("type", second)
		self.assertEqual(second["username"], "user")

	def test_a_failed_row_keeps_the_producers_provenance(self):
		rows = self.rows()
		rows[1]["password"] = ""
		path = _write_producer_artifact(self.artifact, rows)
		result = self.module.import_database(path)
		self.assertEqual((result["created"], result["failed"]), (1, 1))
		failure = result["failures"][0]
		self.assertEqual(failure["row_id"], 2)
		self.assertEqual(failure["source_record_id"], "8")
		self.assertEqual(failure["source_path"], "/vault/records/a.txt")
		self.assertEqual(failure["source_line"], "13")
		self.assertIn("Password", failure["error"])

	def test_an_unknown_format_is_refused_and_reported(self):
		path = _write_producer_artifact(self.artifact, self.rows(), format_marker="frappe_import/2")
		with self.assertRaises(self.frappe.ValidationError) as caught:
			self.module.artifact_summary(path)
		self.assertIn("frappe_import/2", str(caught.exception))
		with self.assertRaises(self.frappe.ValidationError):
			self.module.import_database(path)
		self.assertEqual(self.db.commits, 0)
		self.assertEqual(self.provider.imported, [])
		# The refusal is visible in the job list instead of vanishing with the request.
		jobs = self.module.list_database_import_jobs()
		self.assertEqual(len(jobs), 1)
		self.assertEqual(jobs[0]["state"], "failed")
		self.assertIn("frappe_import/2", jobs[0]["error"])

	def test_the_reader_ignores_the_extra_tables_and_index(self):
		path = _write_producer_artifact(self.artifact, self.rows())
		self.assertEqual(len(list(self.module.iter_artifact_rows(path))), 2)
		connection = sqlite3.connect(path)
		names = {row[0] for row in connection.execute("SELECT name FROM sqlite_master")}
		connection.close()
		self.assertIn("import_skipped", names)
		self.assertIn("idx_frappe_import_source", names)


_PROVIDER_MODULES = (
	"frappe",
	"frappe.core",
	"frappe.core.doctype",
	"frappe.core.doctype.data_import",
	"frappe.core.doctype.data_import.importer",
	"datavault.api.entries",
	"datavault.import_provider",
	"datavault.db_import",
)


@unittest.skipIf(_real_frappe is not None, "isolated source-only provider shape stubs")
class ArtifactProviderShapeTests(unittest.TestCase):
	"""The artifact must fit the real provider, with only its write service stubbed.

	``_import_file_shim`` and ``row_to_import`` are the seam between the artifact and
	``DatavaultEntryImportProvider``. Running the real provider over them keeps that
	seam honest without a bench, and pins the read-only update lookup a dry run uses.
	"""

	def setUp(self):
		self.old_modules = {name: sys.modules.get(name) for name in _PROVIDER_MODULES}
		for name in _PROVIDER_MODULES:
			sys.modules.pop(name, None)

		self.calls = []
		self.target = None

		frappe = types.ModuleType("frappe")
		frappe.ValidationError = type("ValidationError", (Exception,), {})
		frappe.PermissionError = type("PermissionError", (Exception,), {})
		frappe._dict = _Dict
		frappe.session = types.SimpleNamespace(user="tester@example.test")
		frappe.local = types.SimpleNamespace(message_log=[])
		frappe.whitelist = lambda *args, **kwargs: (lambda function: function)
		frappe.has_permission = lambda *args, **kwargs: True
		frappe.get_meta = lambda doctype: types.SimpleNamespace(allow_import=1)
		frappe.get_doc = lambda doctype, name=None: types.SimpleNamespace(name=name, doctype=doctype)
		frappe.db = types.SimpleNamespace(exists=lambda *args, **kwargs: False)
		frappe.cache = lambda: types.SimpleNamespace(
			get_value=lambda key: None, set_value=lambda *a, **k: None
		)
		frappe.logger = lambda name: types.SimpleNamespace(warning=lambda message: None)
		frappe.generate_hash = lambda length=10: "0" * length
		frappe.enqueue = lambda *args, **kwargs: None

		def throw(message, exception=None):
			raise (exception or frappe.ValidationError)(str(message))

		frappe.throw = throw

		importer_module = types.ModuleType("frappe.core.doctype.data_import.importer")
		importer_module.ACTION_INSERT = "Insert"
		importer_module.ACTION_UPDATE = "Update"

		modules = {
			"frappe": frappe,
			"frappe.core": types.ModuleType("frappe.core"),
			"frappe.core.doctype": types.ModuleType("frappe.core.doctype"),
			"frappe.core.doctype.data_import": types.ModuleType("frappe.core.doctype.data_import"),
			"frappe.core.doctype.data_import.importer": importer_module,
		}
		for name, module in modules.items():
			module.__path__ = []
			sys.modules[name] = module
		frappe.core = modules["frappe.core"]
		frappe.core.doctype = modules["frappe.core.doctype"]
		frappe.core.doctype.data_import = modules["frappe.core.doctype.data_import"]

		self.frappe = frappe
		entries = types.ModuleType("datavault.api.entries")
		entries.find_import_entry = self._find_import_entry
		entries.create_import_entry = self._create_import_entry
		entries.update_import_entry = self._update_import_entry
		sys.modules["datavault.api.entries"] = entries

		self.provider_module = importlib.import_module("datavault.import_provider")
		self.db_import = importlib.import_module("datavault.db_import")
		self.provider = self.provider_module.DatavaultEntryImportProvider()

	def tearDown(self):
		for name in _PROVIDER_MODULES:
			sys.modules.pop(name, None)
			old = self.old_modules.get(name)
			if old is not None:
				sys.modules[name] = old

	def _find_import_entry(self, entry_name, values, *, same_fields_only=False):
		self.calls.append(("find", entry_name, dict(values), same_fields_only))
		return self.target

	def _create_import_entry(self, data=None, values=None, links=None, full=True):
		self.calls.append(("create", dict(data or {}), dict(values or {}), full))
		return {"name": "DER-0001"}

	def _update_import_entry(self, name, data=None, values=None, links=None, full=True):
		self.calls.append(("update", name, dict(data or {}), dict(values or {}), full))
		return {"name": name}

	def _rows(self):
		return [
			_row(
				1,
				source_path="/run/passwords.txt",
				source_line="3",
				naming_series="DER-.####",
				type="EMAIL_PASSWORD",
				email_address="user@example.test",
				password="  secret  ",
			),
			_row(2, type="EMAIL_PASSWORD", email_address="broken@example.test"),
		]

	def test_provider_validate_reads_the_artifact_shim(self):
		warnings = self.provider.validate(
			self.db_import._import_file_shim(self._rows(), self.db_import.INSERT)
		)
		self.assertEqual([warning["type"] for warning in warnings], ["info"])
		self.assertEqual([warning["row"] for warning in warnings], [2])
		self.assertIn("Password", warnings[0]["message"])

	def test_provider_creates_from_an_artifact_row(self):
		row = self._rows()[0]
		_document, action = self.provider.import_row(
			_Dict(import_type=self.db_import.INSERT), self.db_import.row_to_import(row)
		)
		self.assertEqual(action, "Insert")
		self.assertEqual(
			self.calls,
			[
				(
					"create",
					{"type": "EMAIL_PASSWORD", "naming_series": "DER-.####"},
					{"email_address": "user@example.test", "password": "  secret  "},
					# The import asks for the name, not the document read back: see _save_entry.
					False,
				)
			],
		)

	def test_a_rewritten_entry_is_not_read_back(self):
		"""The import wants the name; reading the whole entry back is a query per row for nothing."""

		reads = []
		original = self.frappe.get_doc
		self.frappe.get_doc = lambda doctype, name=None: reads.append(name) or original(doctype, name)
		self.addCleanup(setattr, self.frappe, "get_doc", original)
		row = self._rows()[0]
		document, _action = self.provider.import_row(
			_Dict(import_type=self.db_import.INSERT), self.db_import.row_to_import(row)
		)
		self.assertEqual(document.name, "DER-0001")
		self.assertEqual(reads, [], "the name is enough: no document was loaded")
		# A caller that really wants the document still gets it, once.
		self.assertEqual(document.get("type"), None)
		self.assertEqual(len(reads), 1)

	def test_provider_update_lookup_is_read_only(self):
		self.target = {
			"name": "DER-0001",
			"type": "EMAIL_PASSWORD",
			"stored_fields": {"email_address", "password"},
		}
		found = self.provider._find_target(self.db_import.row_to_import(self._rows()[0]), allow_missing=True)
		self.assertEqual(found, self.target)
		self.assertEqual(
			self.calls,
			[
				(
					"find",
					None,
					{"email_address": "user@example.test", "password": "  secret  "},
					True,
				)
			],
		)
		self.assertEqual(
			self.db_import._plan_row(self.provider, self._rows()[0], self.db_import.UPSERT), ("update", None)
		)


@unittest.skipIf(_real_frappe is None, "Frappe bench is not available")
class DatabaseImportIntegrationTests(unittest.TestCase):
	def setUp(self):
		self.db_import = importlib.import_module("datavault.db_import")
		self.suffix = _real_frappe.generate_hash(length=8)
		self.directory = tempfile.mkdtemp()
		self.addCleanup(shutil.rmtree, self.directory, True)
		self.artifact = os.path.join(self.directory, "artifact.sqlite")

	def tearDown(self):
		for doctype, fieldname in (
			("Datavault Entry", "email_address"),
			("Email Datavault", "email_address"),
			("Password Datavault", "password"),
		):
			names = _real_frappe.get_all(
				doctype, filters={fieldname: ["like", f"%{self.suffix}%"]}, pluck="name"
			)
			for name in names:
				_real_frappe.delete_doc(doctype, name, force=True, ignore_permissions=True)

	def _email(self, row_id):
		return f"user-{row_id}-{self.suffix}@example.test"

	def _password(self, row_id):
		return f"secret-{row_id}-{self.suffix}"

	def _artifact(self, rows):
		return _write_artifact(self.artifact, rows)

	def _entry_count(self, email):
		links = _real_frappe.get_all("Email Datavault", filters={"email_address": email}, pluck="name")
		return sum(_real_frappe.db.count("Datavault Entry", {"email_address": link}) for link in links)

	def test_summary_matches_the_artifact(self):
		self._artifact([_email_row(1, email=self._email(1))])
		summary = self.db_import.artifact_summary(self.artifact)
		self.assertEqual(summary["table"], ARTIFACT_TABLE)
		self.assertEqual(summary["rows"], 1)
		self.assertIn("password", summary["value_columns"])

	def test_import_creates_every_row(self):
		self._artifact(
			[
				_email_row(1, email=self._email(1), password=self._password(1)),
				_email_row(2, email=self._email(2), password=self._password(2)),
			]
		)
		result = self.db_import.import_database(self.artifact, batch_size=1)
		self.assertEqual(result["state"], "completed")
		self.assertEqual((result["created"], result["updated"], result["failed"]), (2, 0, 0))
		self.assertEqual(self._entry_count(self._email(1)), 1)
		self.assertEqual(self._entry_count(self._email(2)), 1)

	def test_bad_row_is_isolated(self):
		self._artifact(
			[
				_email_row(1, email=self._email(1), password=self._password(1)),
				_email_row(2, email=self._email(2), password=""),
				_email_row(3, email=self._email(3), password=self._password(3)),
			]
		)
		result = self.db_import.import_database(self.artifact)
		self.assertEqual((result["created"], result["failed"]), (2, 1))
		self.assertEqual(result["state"], "completed_with_errors")
		self.assertEqual(result["failures"][0]["row_id"], 2)
		self.assertNotIn(self._password(1), json.dumps(result))
		self.assertEqual(self._entry_count(self._email(3)), 1)

	def test_lanes_import_every_row_once_on_a_real_site(self):
		rows = [
			_email_row(row_id, email=self._email(row_id), password=self._password(row_id))
			for row_id in range(1, 61)
		]
		self._artifact(rows)
		result = self.db_import.import_database(self.artifact, batch_size=10, worker_lanes=3)
		self.assertEqual(result["state"], "completed")
		self.assertEqual((result["total"], result["processed"], result["created"]), (60, 60, 60))
		self.assertEqual((result["failed"], result["worker_lanes"]), (0, 3))
		self.assertEqual(len(result["lanes"]), 3)
		self.assertEqual([lane["state"] for lane in result["lanes"]], ["done"] * 3)
		self.assertEqual(sum(lane["processed"] for lane in result["lanes"]), 60)
		# Three threads, three connections, one entry per row and no duplicates.
		for row_id in range(1, 61):
			self.assertEqual(self._entry_count(self._email(row_id)), 1)

	def test_dry_run_changes_nothing(self):
		self._artifact([_email_row(1, email=self._email(1), password=self._password(1))])
		before = _real_frappe.db.count("Datavault Entry")
		result = self.db_import.import_database(self.artifact, dry_run=True)
		self.assertTrue(result["dry_run"])
		self.assertEqual((result["created"], result["failed"]), (1, 0))
		self.assertEqual(_real_frappe.db.count("Datavault Entry"), before)
		self.assertEqual(self._entry_count(self._email(1)), 0)

	def test_upsert_rerun_does_not_create_duplicates(self):
		email = self._email(1)
		self._artifact([_email_row(1, email=email, password=self._password(1))])
		first = self.db_import.import_database(self.artifact, import_type="upsert")
		second = self.db_import.import_database(self.artifact, import_type="upsert")
		self.assertEqual((first["created"], first["failed"]), (1, 0))
		self.assertEqual((second["created"], second["updated"], second["failed"]), (0, 1, 0))
		self.assertEqual(self._entry_count(email), 1)

	def test_resume_continues_after_the_last_row(self):
		self._artifact(
			[
				_email_row(row_id, email=self._email(row_id), password=self._password(row_id))
				for row_id in range(1, 5)
			]
		)
		first = self.db_import.import_database(self.artifact, limit=2)
		second = self.db_import.import_database(self.artifact, start_after=first["last_row_id"])
		self.assertEqual((first["created"], first["processed"], first["last_row_id"]), (2, 2, 2))
		self.assertEqual((second["created"], second["processed"]), (2, 2))
		self.assertEqual(self._entry_count(self._email(4)), 1)

	def test_missing_table_is_rejected(self):
		_write_artifact(self.artifact, [], table="other_table")
		with self.assertRaises(self.db_import.ArtifactError):
			self.db_import.artifact_summary(self.artifact)

	def test_preview_uses_the_provider_validate(self):
		self._artifact(
			[
				_email_row(1, email=self._email(1), password=self._password(1)),
				_email_row(2, email=self._email(2), password=""),
			]
		)
		preview = self.db_import.inspect_database_api(self.artifact)
		self.assertEqual(preview["rows"], 2)
		self.assertGreaterEqual(preview["preview"]["warnings"], 1)
		self.assertNotIn(self._password(1), json.dumps(preview))

	def test_import_type_labels_match_the_provider(self):
		from datavault.import_provider import _UPDATE, _UPSERT

		self.assertEqual(self.db_import.UPDATE, _UPDATE)
		self.assertEqual(self.db_import.UPSERT, _UPSERT)
		self.assertEqual(self.db_import.INSERT, "Insert New Records")


if __name__ == "__main__":
	unittest.main()
