"""Discovery, on real files: what a folder holds, and what must never be read.

Every fixture here is a real SQLite file written by `sqlite3`, because the question the scanner
answers ("is this an artifact?") is decided by the file's header and schema, not by its name. A
mocked `os.listdir` would test the mock.
"""

from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

import datavault.artifact_scan as artifact_scan
from datavault.artifact_scan import (
	DATAVAULT,
	EMPTY,
	LOCKED,
	NOT_DATAVAULT,
	NOT_SQLITE,
	OTHER,
	OUTSIDE_ROOT,
	SQLITE,
	describe,
	is_importable,
	is_sidecar,
	looks_like_sqlite,
	quick_fingerprint,
	resolve_root,
	scan,
)
from datavault.db_import_contract import (
	ARTIFACT_FORMAT,
	ARTIFACT_TABLE,
	FORMAT_KEY,
	REQUIRED_COLUMNS,
	SUMMARY_TABLE,
)


def make_artifact(path: Path, rows: int = 3, format_marker: str | None = ARTIFACT_FORMAT) -> Path:
	"""Write the artifact the CLI writes: one table of rows and the organizer's own summary."""

	path.parent.mkdir(parents=True, exist_ok=True)
	path.unlink(missing_ok=True)
	connection = sqlite3.connect(path)
	columns = ", ".join(f'"{name}" TEXT' for name in REQUIRED_COLUMNS)
	connection.execute(f"CREATE TABLE {ARTIFACT_TABLE} ({columns})")
	for index in range(rows):
		placeholders = ", ".join("?" for _ in REQUIRED_COLUMNS)
		connection.execute(
			f"INSERT INTO {ARTIFACT_TABLE} VALUES ({placeholders})",
			[f"value-{index}" for _ in REQUIRED_COLUMNS],
		)
	if format_marker is not None:
		connection.execute(f"CREATE TABLE {SUMMARY_TABLE} (key TEXT, value TEXT)")
		connection.execute(f"INSERT INTO {SUMMARY_TABLE} VALUES (?, ?)", (FORMAT_KEY, format_marker))
	connection.commit()
	connection.close()
	return path


def make_sqlite(path: Path, table: str = "something") -> Path:
	path.parent.mkdir(parents=True, exist_ok=True)
	connection = sqlite3.connect(path)
	connection.execute(f"CREATE TABLE {table} (id INTEGER)")
	connection.execute(f"INSERT INTO {table} VALUES (1)")
	connection.commit()
	connection.close()
	return path


class ScanBudgetTests(unittest.TestCase):
	def setUp(self):
		self.root = Path(tempfile.mkdtemp())
		self.addCleanup(lambda: __import__("shutil").rmtree(self.root, ignore_errors=True))

	def test_a_scan_can_skip_the_row_count(self):
		path = make_artifact(self.root / "jan.sqlite", rows=4)
		described = describe(path, count_rows=False)
		self.assertEqual(described["kind"], DATAVAULT)
		self.assertIsNone(described["rows"])
		self.assertEqual(describe(path)["rows"], 4)

	def test_a_scan_without_counts_still_tells_a_database_from_a_file(self):
		make_artifact(self.root / "jan.sqlite", rows=4)
		make_sqlite(self.root / "other.db")
		(self.root / "notes.txt").write_text("not a database")
		report = scan(self.root, count_rows=False)
		kinds = {item["name"]: item["kind"] for item in report["candidates"]}
		self.assertEqual(kinds, {"jan.sqlite": DATAVAULT, "other.db": SQLITE, "notes.txt": OTHER})

	def test_a_file_too_big_to_count_is_still_read_as_an_artifact(self):
		path = make_artifact(self.root / "huge.sqlite", rows=4)
		found = describe(path, count_rows_max_bytes=1)
		self.assertEqual(found["kind"], DATAVAULT, "skipping the count must not change what it is")
		self.assertIsNone(found["rows"], "a count it did not run is unknown, not zero")

	def test_a_count_is_skipped_once_the_file_is_big_enough(self):
		path = make_artifact(self.root / "big.sqlite", rows=2000)
		self.assertEqual(describe(path, count_rows_max_bytes=10 * 1024 * 1024)["rows"], 2000)
		self.assertIsNone(describe(path, count_rows_max_bytes=1024)["rows"], "no count, no number")

	def test_a_scan_reuses_what_the_ledger_already_knows(self):
		make_artifact(self.root / "jan.sqlite", rows=6)
		make_sqlite(self.root / "other.db")
		first = scan(self.root)
		reuse = {item["path"]: {**item, "rows_total": item["rows"]} for item in first["candidates"]}
		opened = []
		original = artifact_scan.open_readonly
		artifact_scan.open_readonly = lambda path, **kwargs: opened.append(path) or original(path, **kwargs)
		self.addCleanup(setattr, artifact_scan, "open_readonly", original)
		second = scan(self.root, reuse=reuse)
		self.assertEqual(opened, [], "an unchanged file is not opened again")
		self.assertEqual(second["counts"]["cached"], 2)
		by_name = {item["name"]: item for item in second["candidates"]}
		self.assertEqual(by_name["jan.sqlite"]["kind"], DATAVAULT)
		self.assertEqual(by_name["jan.sqlite"]["rows"], 6)
		self.assertTrue(by_name["other.db"]["cached"])

	def test_a_rewritten_file_is_read_again(self):
		path = make_artifact(self.root / "jan.sqlite", rows=2)
		first = scan(self.root)
		reuse = {item["path"]: {**item, "rows_total": item["rows"]} for item in first["candidates"]}
		path.write_bytes(path.read_bytes() + b"x" * 4096)
		second = scan(self.root, reuse=reuse)
		self.assertEqual(second["counts"]["cached"], 0, "a file that moved is described again")

	def test_a_scan_that_runs_out_of_time_lists_what_it_did_not_read(self):
		for index in range(5):
			make_artifact(self.root / f"a{index}.sqlite")
		clock = iter(range(0, 200))
		original = artifact_scan.time.monotonic
		artifact_scan.time.monotonic = lambda: next(clock)
		self.addCleanup(setattr, artifact_scan.time, "monotonic", original)
		report = scan(self.root, time_budget=3)
		self.assertTrue(report["truncated"])
		self.assertEqual(report["truncated_reason"], "seconds")
		deferred = [item for item in report["candidates"] if item["deferred"]]
		self.assertTrue(deferred, "the files it did not open are listed as deferred")
		self.assertEqual(report["counts"]["deferred"], len(deferred))
		self.assertEqual(len(report["candidates"]), 5, "every file is still listed")
		for item in deferred:
			self.assertEqual(item["reason"], "deferred")
			self.assertEqual(item["fingerprint"], "", "a deferred file is not read")

	def test_a_scan_that_runs_out_of_time_still_reads_the_newest_file(self):
		oldest = make_artifact(self.root / "old.sqlite", rows=2)
		newest = make_artifact(self.root / "new.sqlite", rows=3)
		stamp = oldest.stat().st_mtime
		os.utime(oldest, (stamp - 60, stamp - 60))
		os.utime(newest, (stamp + 60, stamp + 60))
		clock = iter(range(0, 200))
		original = artifact_scan.time.monotonic
		artifact_scan.time.monotonic = lambda: next(clock)
		self.addCleanup(setattr, artifact_scan.time, "monotonic", original)
		report = scan(self.root, time_budget=2)
		by_name = {item["name"]: item for item in report["candidates"]}
		self.assertFalse(by_name["new.sqlite"]["deferred"], "the newest file is the one worth reading")
		self.assertTrue(by_name["old.sqlite"]["deferred"])

	def test_a_scan_inside_its_budget_reads_the_whole_folder(self):
		for index in range(3):
			make_artifact(self.root / f"a{index}.sqlite")
		report = scan(self.root, time_budget=30)
		self.assertFalse(report["truncated"])
		self.assertEqual(report["truncated_reason"], "")
		self.assertEqual(len(report["candidates"]), 3)
		self.assertGreaterEqual(report["seconds"], 0.0)


class ScanTests(unittest.TestCase):
	def setUp(self):
		self.root = Path(tempfile.mkdtemp())
		self.addCleanup(lambda: __import__("shutil").rmtree(self.root, ignore_errors=True))

	def test_a_folder_of_mixed_files_is_described_by_content(self):
		make_artifact(self.root / "one.sqlite")
		make_sqlite(self.root / "other.db")
		(self.root / "notes.txt").write_text("not a database", encoding="utf-8")
		report = scan(self.root)
		kinds = {item["name"]: item["kind"] for item in report["candidates"]}
		self.assertEqual(kinds["one.sqlite"], DATAVAULT)
		self.assertEqual(kinds["other.db"], SQLITE)
		self.assertEqual(kinds["notes.txt"], OTHER)
		self.assertEqual(
			report["counts"],
			{
				"files": 3,
				"deferred": 0,
				"datavault": 1,
				"sqlite": 1,
				"other": 1,
				"skipped": 0,
				"cached": 0,
			},
		)

	def test_an_artifact_is_recognised_by_its_header_not_its_name(self):
		# A backup made by `cp` or a scp rename must still be importable.
		make_artifact(self.root / "artifact.sqlite.bak")
		report = scan(self.root)
		self.assertEqual(report["candidates"][0]["kind"], DATAVAULT)
		self.assertTrue(looks_like_sqlite(self.root / "artifact.sqlite.bak"))

	def test_the_row_count_and_format_marker_come_from_the_file(self):
		make_artifact(self.root / "five.sqlite", rows=5)
		candidate = scan(self.root)["candidates"][0]
		self.assertEqual(candidate["rows"], 5)
		self.assertEqual(candidate["format"], ARTIFACT_FORMAT)
		self.assertTrue(is_importable(candidate))

	def test_an_unknown_format_marker_is_not_offered(self):
		make_artifact(self.root / "future.sqlite", format_marker="frappe_import/99")
		candidate = scan(self.root)["candidates"][0]
		self.assertEqual(candidate["kind"], DATAVAULT)
		self.assertFalse(is_importable(candidate), "a format this app cannot read must not be offered")

	def test_a_sqlite_file_without_the_contract_is_reported_not_offered(self):
		make_sqlite(self.root / "plain.db", table="whatever")
		candidate = scan(self.root)["candidates"][0]
		self.assertEqual(candidate["kind"], SQLITE)
		self.assertEqual(candidate["reason"], NOT_DATAVAULT)
		self.assertFalse(is_importable(candidate))

	def test_an_artifact_missing_a_required_column_is_refused(self):
		path = self.root / "short.sqlite"
		connection = sqlite3.connect(path)
		connection.execute(f"CREATE TABLE {ARTIFACT_TABLE} (row_id TEXT, type TEXT)")
		connection.commit()
		connection.close()
		self.assertEqual(describe(path)["reason"], NOT_DATAVAULT)

	def test_sidecars_and_hidden_files_are_skipped_and_said_so(self):
		make_artifact(self.root / "one.sqlite")
		for sidecar in ("one.sqlite-wal", "one.sqlite-shm", "one.sqlite-journal", "half.sqlite.part"):
			(self.root / sidecar).write_bytes(b"")
		(self.root / ".hidden.sqlite").write_bytes(b"")
		report = scan(self.root)
		self.assertEqual([item["name"] for item in report["candidates"]], ["one.sqlite"])
		self.assertEqual({item["reason"] for item in report["skipped"]}, {LOCKED})
		self.assertEqual(report["counts"]["skipped"], 5)
		self.assertTrue(is_sidecar("x.sqlite-wal"))
		self.assertFalse(is_sidecar("x.sqlite"))

	def test_subfolders_are_read_up_to_the_depth_limit(self):
		make_artifact(self.root / "a" / "b" / "deep.sqlite")
		make_artifact(self.root / "a" / "shallow.sqlite")

		def names(report):
			return sorted(item["name"] for item in report["candidates"])

		# depth counts folders below the root: 0 reads only the root, 1 opens `a`, 2 opens `a/b`.
		self.assertEqual(names(scan(self.root, max_depth=2)), ["deep.sqlite", "shallow.sqlite"])
		self.assertEqual(names(scan(self.root, max_depth=1)), ["shallow.sqlite"])
		self.assertEqual(names(scan(self.root, max_depth=0)), [])

	def test_a_symlink_is_never_followed(self):
		outside = Path(tempfile.mkdtemp())
		self.addCleanup(lambda: __import__("shutil").rmtree(outside, ignore_errors=True))
		make_artifact(outside / "secret.sqlite")
		os.symlink(outside / "secret.sqlite", self.root / "link.sqlite")
		os.symlink(outside, self.root / "linkdir")
		report = scan(self.root)
		self.assertEqual(report["candidates"], [])
		self.assertTrue(all(item["reason"] == OUTSIDE_ROOT for item in report["skipped"]))

	def test_a_missing_folder_is_an_answer_not_an_exception(self):
		report = scan(self.root / "nowhere")
		self.assertEqual((report["exists"], report["candidates"], report["counts"]["files"]), (False, [], 0))

	def test_max_files_stops_the_walk_and_says_it_did(self):
		for index in range(5):
			make_artifact(self.root / f"{index}.sqlite", rows=1)
		report = scan(self.root, max_files=2)
		self.assertEqual(len(report["candidates"]), 2)
		self.assertTrue(report["truncated"])

	def test_newest_first_is_the_order_both_list_and_import_use(self):
		old = make_artifact(self.root / "old.sqlite", rows=1)
		new = make_artifact(self.root / "new.sqlite", rows=1)
		os.utime(old, (1_600_000_000, 1_600_000_000))
		os.utime(new, (1_700_000_000, 1_700_000_000))
		self.assertEqual(
			[item["name"] for item in scan(self.root)["candidates"]], ["new.sqlite", "old.sqlite"]
		)

	def test_the_fingerprint_moves_only_when_the_file_does(self):
		path = make_artifact(self.root / "one.sqlite", rows=2)
		first = quick_fingerprint(path)
		self.assertEqual(first, quick_fingerprint(path))
		make_artifact(self.root / "two.sqlite", rows=2)
		self.assertEqual(first, quick_fingerprint(self.root / "two.sqlite"), "same bytes, same fingerprint")
		make_artifact(path, rows=9)
		self.assertNotEqual(first, quick_fingerprint(path))

	def test_a_file_that_is_not_a_database_is_never_opened_as_one(self):
		path = self.root / "fake.sqlite"
		path.write_bytes(b"PK\x03\x04 this is a zip")
		description = describe(path)
		self.assertEqual((description["kind"], description["reason"]), (OTHER, NOT_SQLITE))

	def test_an_empty_file_says_so(self):
		path = self.root / "zero.sqlite"
		path.write_bytes(b"")
		self.assertEqual(describe(path)["reason"], EMPTY)

	def test_a_corrupt_database_is_unreadable_not_a_crash(self):
		path = self.root / "corrupt.sqlite"
		path.write_bytes(b"SQLite format 3\x00" + os.urandom(2048))
		description = describe(path)
		self.assertIn(description["kind"], (SQLITE, OTHER))
		self.assertFalse(is_importable(description))

	def test_describing_without_opening_is_what_a_first_paint_uses(self):
		make_artifact(self.root / "one.sqlite")
		(self.root / "notes.txt").write_text("x", encoding="utf-8")
		report = scan(self.root, describe_files=False)
		self.assertEqual(report["counts"]["files"], 2)
		self.assertTrue(all(item["kind"] == OTHER for item in report["candidates"]))
		reasons = {item["name"]: item["reason"] for item in report["candidates"]}
		self.assertEqual(reasons["notes.txt"], NOT_SQLITE)
		self.assertIsNone(reasons["one.sqlite"], "a listed suffix is left undecided until it is opened")

	def test_resolve_root_expands_quotes_and_a_tilde(self):
		self.assertEqual(resolve_root(f'"{self.root}"'), self.root)
		self.assertTrue(str(resolve_root("~/artifacts")).endswith("/artifacts"))
		self.assertEqual(resolve_root(""), Path(os.path.abspath(".")))


if __name__ == "__main__":
	unittest.main()
