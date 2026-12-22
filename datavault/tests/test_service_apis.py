"""Source-only regressions for the search, export, and bulk API layers."""

from __future__ import annotations

import contextlib
import importlib
import sys
import types
import unittest

try:
	import frappe as _real_frappe
except ImportError:
	_real_frappe = None

_APP_MODULES = (
	"datavault.api.bulk",
	"datavault.api.entries",
	"datavault.api.exports",
	"datavault.api.search",
	"datavault.api.security",
	"datavault.api.transactions",
	"datavault.api.values",
	"datavault.native_values",
	"datavault.case_folding",
	"datavault.search.engine",
)


class _Flags(dict):
	"""Frappe's flags allow both item and attribute access."""

	__setattr__ = dict.__setitem__


class _Callbacks:
	def __init__(self):
		self.pending = []

	def __len__(self):
		return len(self.pending)

	def add(self, callback):
		self.pending.append(callback)


class _Database:
	"""Minimal transaction with Frappe's after-commit callback semantics."""

	db_type = "mariadb"
	execution_timeout = None

	def __init__(self):
		self.after_commit = _Callbacks()
		self.before_commit = _Callbacks()
		self.transaction_writes = 0
		self.commits = 0
		self.rollbacks = 0

	def commit(self):
		self.commits += 1
		pending, self.after_commit.pending = self.after_commit.pending, []
		for callback in pending:
			callback()

	def rollback(self):
		self.rollbacks += 1
		self.after_commit.pending = []


class _Cache:
	def __init__(self):
		self.values = {}

	def get_value(self, key):
		return self.values.get(key)

	def set_value(self, key, value, **kwargs):
		self.values[key] = dict(value) if isinstance(value, dict) else value


@unittest.skipIf(_real_frappe is not None, "isolated source-only service API stubs")
class ServiceApiTests(unittest.TestCase):
	def setUp(self):
		self.old_modules = {
			name: module
			for name, module in sys.modules.items()
			if name == "frappe" or name.startswith("frappe.") or name in _APP_MODULES
		}
		self._clear_modules()
		self.methods = {}
		self.access_logs = []
		self.log_messages = []

		frappe = types.ModuleType("frappe")
		frappe.__path__ = []
		frappe.ValidationError = type("ValidationError", (Exception,), {})
		frappe.PermissionError = type("PermissionError", (Exception,), {})
		frappe.QueryDeadlockError = type("QueryDeadlockError", (Exception,), {})
		frappe.local = types.SimpleNamespace(message_log=[])
		frappe.NotFoundError = type("NotFoundError", (Exception,), {})
		frappe.session = types.SimpleNamespace(user="test@example.com")
		frappe.flags = _Flags()
		frappe.conf = types.SimpleNamespace(db_type="mariadb")
		frappe.db = self.db = _Database()
		self.cache = _Cache()
		frappe.cache = lambda: self.cache
		frappe.has_permission = lambda *args, **kwargs: True
		frappe.set_user = lambda user: None
		frappe.logger = lambda name=None: types.SimpleNamespace(warning=self.log_messages.append)

		def whitelist(methods=None, **kwargs):
			def register(function):
				self.methods[function.__name__] = methods
				return function

			return register

		def throw(message, exception=frappe.ValidationError, *args, **kwargs):
			raise exception(message)

		frappe.whitelist = whitelist
		frappe.throw = throw
		sys.modules["frappe"] = frappe
		self.frappe = frappe

		model = types.ModuleType("frappe.model")
		model.get_permitted_fields = lambda *args, **kwargs: []
		sys.modules["frappe.model"] = model
		access_log = types.ModuleType("frappe.core.doctype.access_log.access_log")
		access_log.make_access_log = lambda **kwargs: self.access_logs.append(kwargs)
		sys.modules["frappe.core.doctype.access_log.access_log"] = access_log

		self.search = importlib.import_module("datavault.api.search")
		self.exports = importlib.import_module("datavault.api.exports")
		self.bulk = importlib.import_module("datavault.api.bulk")

	def tearDown(self):
		self._clear_modules()
		sys.modules.update(self.old_modules)

	@staticmethod
	def _clear_modules():
		for name in list(sys.modules):
			if name == "frappe" or name.startswith("frappe.") or name in _APP_MODULES:
				sys.modules.pop(name, None)

	# Search and HTTP contract

	def test_endpoints_that_receive_values_only_accept_post(self):
		for name in (
			"resolve_link",
			"create_entry",
			"update_entry",
			"find_or_create_value",
			"bulk_create_entries",
			"retry_failed_entries",
			# Reads whose arguments can contain a stored value: a GET request would
			# leave it in web server logs and browser history.
			"validate_entry",
			"lookup_value",
			"global_search",
			"exact_search",
			"advanced_search",
			"combination_search",
			"get_result_count",
			"explain_search",
			"export_search_results",
		):
			with self.subTest(name=name):
				self.assertEqual(self.methods[name], ["POST"])
		self.assertIsNone(self.methods["get_entry"])

	def test_wrappers_forward_only_supported_search_arguments(self):
		calls = []
		self.search.execute_search = lambda query, **kwargs: calls.append((query, kwargs)) or {}
		self.search.exact_search("alice", page=2)
		self.search.get_result_count("alice", mode="prefix")
		self.assertEqual((calls[0][1]["mode"], calls[0][1]["page"]), ("exact", 2))
		self.assertEqual((calls[1][1]["mode"], calls[1][1]["count_only"]), ("prefix", True))

	def test_wrappers_have_no_catch_all_for_request_metadata(self):
		import inspect

		for function in (self.search.exact_search, self.search.get_result_count):
			kinds = {parameter.kind for parameter in inspect.signature(function).parameters.values()}
			self.assertNotIn(inspect.Parameter.VAR_KEYWORD, kinds)

	def test_explain_search_reports_a_malformed_query_as_validation(self):
		self.frappe.get_roles = lambda: ["System Manager"]
		with self.assertRaises(self.frappe.ValidationError):
			self.search.explain_search("email:foo AND")

	def test_case_folding_keeps_mariadb_columns_indexable(self):
		folding = importlib.import_module("datavault.case_folding")
		self.assertEqual(folding.fold_case("`column`"), "`column`")
		self.db.db_type = "postgres"
		self.assertEqual(folding.fold_case("column"), "LOWER(column)")
		self.assertEqual(folding.fold_case("column", ascii_only=True), 'LOWER(column COLLATE "C")')

	def test_text_without_other_letter_cases_uses_the_indexed_comparison(self):
		folding = importlib.import_module("datavault.case_folding")
		for value, expected in (("Abc 1", True), ("مرحبا", True), ("Émile", False), ("ß", False)):
			with self.subTest(value=value):
				self.assertEqual(folding.folds_as_ascii(value), expected)

	def test_naming_series_follow_the_installed_doctype(self):
		engine = importlib.import_module("datavault.search.engine")
		field = types.SimpleNamespace(options="DER-.####\nCUSTOM-.####\n")
		self.frappe.get_meta = lambda doctype: types.SimpleNamespace(get_field=lambda name: field)
		self.assertEqual(engine.naming_series_options(), ["DER-.####", "CUSTOM-.####"])

	# Exports

	def _install_rows(self, count):
		rows = [{"name": f"DER-{index}"} for index in range(count)]
		calls = []

		def execute_search(query, *, first_rows, **kwargs):
			calls.append(first_rows)
			return {"total": count, "results": rows[:first_rows]}

		self.exports.execute_search = execute_search
		return rows, calls

	def _filtered_rows(self, max_rows):
		names = ("scopes", "types", "filters", "sort", "filter_groups")
		return self.exports._filtered_rows(
			query="",
			mode="partial",
			scope="all",
			exclude_query="",
			max_rows=max_rows,
			**dict.fromkeys(names),
		)

	def test_export_reads_its_rows_with_one_search(self):
		# Every page repeats the whole search, so paging made large exports time out.
		rows, calls = self._install_rows(1000)
		collected, total = self._filtered_rows(250)
		self.assertEqual((collected, total, calls), (rows[:250], 1000, [250]))

	def test_export_is_logged_without_the_search_text(self):
		self._install_rows(3)
		result = self.exports.export_search_results(query="confidential-term", columns=["name"])
		self.assertEqual(result["rows"], 3)
		self.assertEqual(len(self.access_logs), 1)
		self.assertEqual(self.access_logs[0]["filters"], {"scope": "filtered", "rows": 3})
		self.assertNotIn("confidential-term", str(self.access_logs))

	# Bulk

	def _install_create_entry(self, failures=()):
		created = []

		def create_entry(entry):
			if entry["username"] in failures:
				raise ValueError(f"must not be logged: {entry['username']}")
			created.append(entry["username"])
			return {"name": f"DER-{len(created)}"}

		self.bulk.create_entry = create_entry
		return created

	def test_rolled_back_bulk_request_is_not_skipped_on_retry(self):
		created = self._install_create_entry()
		entries = [{"username": "alice", "idempotency_key": "row-1"}]
		self.bulk.bulk_create_entries(entries)
		self.db.rollback()
		self.bulk.bulk_create_entries(entries)
		self.db.commit()
		self.assertEqual(created, ["alice", "alice"])
		# Once the entry is durable, a further retry is skipped.
		result = self.bulk.bulk_create_entries(entries)
		self.assertEqual(created, ["alice", "alice"])
		self.assertEqual((result["processed"], result["failures"]), (1, []))

	def test_duplicate_key_in_one_request_is_created_once(self):
		created = self._install_create_entry()
		self.bulk.bulk_create_entries(
			[{"username": "alice", "idempotency_key": "x"}, {"username": "bob", "idempotency_key": "x"}]
		)
		self.assertEqual(created, ["alice"])

	def test_bulk_failure_logs_only_the_exception_type(self):
		self._install_create_entry(failures={"alice"})
		result = self.bulk.bulk_create_entries([{"username": "alice"}, {"username": "bob"}])
		self.assertEqual([failure["index"] for failure in result["failures"]], [0])
		self.assertEqual(len(self.log_messages), 1)
		self.assertIn("ValueError", self.log_messages[0])
		self.assertNotIn("alice", self.log_messages[0])

	def test_background_progress_is_reported_after_each_commit(self):
		self._install_create_entry()
		observed = []
		original = self.bulk._set_status

		def set_status(job_id, status):
			observed.append((self.db.commits, status["processed"]))
			original(job_id, status)

		self.bulk._set_status = set_status
		entries = [{"username": name} for name in ("a", "b", "c")]
		self.bulk._process_background(entries, 2, "test@example.com", "job")
		self.assertEqual(observed, [(0, 0), (1, 2), (2, 3), (2, 3)])
		status = self.bulk.get_bulk_status("job")
		self.assertEqual(status["state"], "completed")
		self.assertIn("updated_at", status)

	def _deadlock_once_after(self, created, count):
		"""Fail like a database that discarded the whole transaction, once."""

		create_entry = self.bulk.create_entry
		remaining = [1]

		def conflicting(entry):
			if remaining[0] and len(created) == count:
				remaining[0] = 0
				raise self.frappe.QueryDeadlockError("lost")
			return create_entry(entry)

		self.bulk.create_entry = conflicting

	def test_background_batch_is_repeated_after_a_conflict(self):
		created = self._install_create_entry()
		self._deadlock_once_after(created, 3)
		entries = [{"username": name, "idempotency_key": name} for name in ("a", "b", "c", "d")]
		status = self.bulk._process_background(
			self.bulk._normalize_entries(entries), 2, "test@example.com", "job"
		)
		# "c" was undone with the conflict on "d"; the committed first batch was not.
		self.assertEqual(created, ["a", "b", "c", "c", "d"])
		self.assertEqual((status["state"], status["processed"]), ("completed", 4))
		self.assertEqual((self.db.commits, self.db.rollbacks), (2, 1))

	def test_inline_request_is_repeated_as_a_whole_after_a_conflict(self):
		created = self._install_create_entry()
		self._deadlock_once_after(created, 1)
		status = self.bulk.bulk_create_entries([{"username": "a"}, {"username": "b"}])
		self.assertEqual(created, ["a", "a", "b"])
		self.assertEqual((status["processed"], status["failures"]), (2, []))

	def test_conflict_never_discards_work_of_the_caller(self):
		created = self._install_create_entry()
		self._deadlock_once_after(created, 0)
		self.db.transaction_writes = 1
		with self.assertRaises(self.bulk.run_with_retry.__globals__["ConcurrentUpdateError"]):
			self.bulk.bulk_create_entries([{"username": "a"}])
		self.assertEqual((created, self.db.rollbacks), ([], 0))

	def test_background_job_refuses_another_users_payload(self):
		with self.assertRaises(self.frappe.PermissionError):
			self.bulk._process_background([{"username": "a"}], 1, "other@example.com", "job")

	def test_date_filters_use_site_time_and_include_the_end(self):
		engine = importlib.import_module("datavault.search.engine")
		utils = types.ModuleType("frappe.utils")
		utils.get_system_timezone = lambda: "Europe/Amsterdam"
		sys.modules["frappe.utils"] = utils
		self.assertEqual(engine._date_value("2026-07-01T10:00:00Z"), "2026-07-01 12:00:00")
		self.assertEqual(engine._date_value("2026-07-01", end=True), "2026-07-02 00:00:00")
		self.assertEqual(engine._date_value("2026-07-01 10:00:00", end=True), "2026-07-01 10:00:00.000001")

	def test_postgres_plan_is_readable_and_redacted(self):
		engine = importlib.import_module("datavault.search.engine")
		plan = {
			"Node Type": "Nested Loop",
			"Plans": [{"Node Type": "Seq Scan", "Relation Name": "tabX", "Filter": "a = 'secret'"}],
		}
		rows = [self.search._redact_plan_row(row) for row in engine._flatten_plan(plan)]
		self.assertEqual([row["Node Type"] for row in rows], ["Nested Loop", "Seq Scan"])
		self.assertEqual((rows[1]["depth"], rows[1]["Relation Name"]), (1, "tabX"))
		self.assertNotIn("secret", str(rows))

	def test_job_queued_by_an_older_version_is_still_readable(self):
		entries = [{"username": "alice"}]
		self.assertEqual(self.bulk._open_entries(entries), entries)

	def test_background_crash_is_reported_as_failed(self):
		self._install_create_entry()

		def commit():
			raise RuntimeError("connection lost")

		self.db.commit = commit
		with contextlib.suppress(RuntimeError):
			self.bulk._process_background([{"username": "a"}], 1, "test@example.com", "job")
		status = self.bulk.get_bulk_status("job")
		self.assertEqual((status["state"], status["processed"]), ("failed", 0))


if __name__ == "__main__":
	unittest.main()
