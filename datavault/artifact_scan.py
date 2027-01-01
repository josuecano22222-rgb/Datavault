"""Find the database artifacts an operator has dropped in a folder, and say what each one is.

The importer used to begin with a path a human typed. A folder of `datavault organize` output does
not need that: every file in it can be described the same way, so the Desk can offer a list instead
of a text field, and the same file is never imported twice by accident.

This module is deliberately **Frappe-free**: it opens files, reads headers, and returns plain dicts,
so the scanning rules can be unit tested against real SQLite files with plain `unittest`. The
ledger (what has already been imported) lives in `datavault.import_ledger`, and the whitelisted
endpoints in `datavault.api.import_queue`.

Two safety rules run through everything here:

- a scan never leaves its folder: symlinks are not followed, `..` cannot escape the root, and a
  path outside the resolved root is refused;
- a scan never opens a file for writing. SQLite is opened with `mode=ro` and `query_only`, exactly
  as the importer does, so describing a database cannot change it.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import time
from pathlib import Path
from typing import Any, Final

from datavault.db_import_contract import (
	ARTIFACT_FORMAT,
	ARTIFACT_TABLE,
	FORMAT_KEY,
	REQUIRED_COLUMNS,
	SUMMARY_TABLE,
)

#: A SQLite database always begins with these sixteen bytes; the extension is a convention, not a
#: fact, so the header decides and the suffix only decides what to look at first.
SQLITE_MAGIC: Final = b"SQLite format 3\x00"

#: Suffixes worth opening. Anything else in the folder is reported, not read, unless it is SQLite by
#: its header — a backup named `.sqlite.bak` still imports.
DEFAULT_EXTENSIONS: Final = (".sqlite", ".sqlite3", ".db", ".db3", ".s3db", ".sl3")

#: Files SQLite writes beside a database, plus the half-written files a copy leaves behind. None of
#: them is a database, and importing one would either fail or, worse, succeed on a partial copy.
SIDECAR_SUFFIXES: Final = ("-wal", "-shm", "-journal", ".tmp", ".part", ".crdownload", ".lock")

#: How much of a file the cheap fingerprint reads from each end. This is a "has it changed since we
#: looked?" question, not a security hash, and a scan must not read a gigabyte to answer it.
FINGERPRINT_BYTES: Final = 64 * 1024

#: `COUNT(*)` walks a whole table, and on a multi-gigabyte artifact that is minutes of disk, not
#: milliseconds. The number is informational here (the import reports the counts it actually
#: processed), so a file above this size is not counted at all and its row count stays unknown.
ROW_COUNT_MAX_BYTES: Final = 128 * 1024 * 1024

DEFAULT_MAX_DEPTH: Final = 3
DEFAULT_MAX_FILES: Final = 2000
SQLITE_TIMEOUT_SECONDS: Final = 5

#: Why a file was not offered. Codes, not sentences: the Desk translates them, and a code cannot
#: carry a stored value into a log.
NOT_SQLITE: Final = "not_sqlite"
NOT_DATAVAULT: Final = "not_datavault"
LOCKED: Final = "locked"
UNREADABLE: Final = "unreadable"
TOO_LARGE_DEPTH: Final = "too_deep"
OUTSIDE_ROOT: Final = "outside_root"
#: A file this scan did not open because its time budget ran out. Not a verdict on the file.
DEFERRED: Final = "deferred"
EMPTY: Final = "empty"

#: `kind` values a candidate can have.
DATAVAULT: Final = "datavault"
SQLITE: Final = "sqlite"
OTHER: Final = "other"


def resolve_root(folder: Any) -> Path:
	"""Return the folder to scan, with `~` and quotes resolved the way the importer resolves paths."""

	text = str(folder or "").strip()
	for quote in ('"', "'"):
		if len(text) > 1 and text[0] == quote and text[-1] == quote:
			text = text[1:-1].strip()
	return Path(os.path.abspath(os.path.expanduser(text or ".")))


def _inside(root: Path, path: Path) -> bool:
	"""True when `path` really sits under `root` once symlinks are resolved."""

	try:
		path.resolve(strict=False).relative_to(root.resolve())
	except ValueError:
		return False
	return True


def is_sidecar(name: str) -> bool:
	return name.endswith(SIDECAR_SUFFIXES)


def looks_like_sqlite(path: Path) -> bool:
	"""Decide by header, not by suffix: a renamed copy is still a database."""

	try:
		with path.open("rb") as handle:
			return handle.read(len(SQLITE_MAGIC)) == SQLITE_MAGIC
	except OSError:
		return False


def quick_fingerprint(path: Path) -> str:
	"""A cheap digest of a file: its size and the bytes at both ends.

	Two copies of one database taken at different times usually differ in the middle rather than at
	the ends, and the ledger also stores the full digest computed during an import, so a "has this
	changed?" answer costs one `read` per end instead of a full pass over the file.
	"""

	try:
		size = path.stat().st_size
		digest = hashlib.sha256(str(size).encode("ascii"))
		with path.open("rb") as handle:
			digest.update(handle.read(FINGERPRINT_BYTES))
			if size > FINGERPRINT_BYTES:
				handle.seek(max(FINGERPRINT_BYTES, size - FINGERPRINT_BYTES))
				digest.update(handle.read(FINGERPRINT_BYTES))
		return digest.hexdigest()
	except OSError:
		return ""


def open_readonly(path: Path) -> sqlite3.Connection:
	connection = sqlite3.connect(
		f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=SQLITE_TIMEOUT_SECONDS
	)
	connection.row_factory = sqlite3.Row
	connection.execute("PRAGMA query_only = ON")
	return connection


def _tables(connection: sqlite3.Connection) -> set[str]:
	rows = connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
	return {str(row[0]).casefold() for row in rows}


def _columns(connection: sqlite3.Connection, table: str) -> set[str]:
	rows = connection.execute(f"PRAGMA table_info('{table}')").fetchall()
	return {str(row[1]).casefold() for row in rows}


def _format_marker(connection: sqlite3.Connection) -> str | None:
	if SUMMARY_TABLE.casefold() not in _tables(connection):
		return None
	try:
		row = connection.execute(f"SELECT value FROM {SUMMARY_TABLE} WHERE key = ?", (FORMAT_KEY,)).fetchone()
	except sqlite3.DatabaseError:
		# Older organizers used two columns rather than key/value; the marker is optional anyway.
		return None
	return str(row[0]) if row and row[0] is not None else None


def _row_count(
	connection: sqlite3.Connection,
	*,
	size: int = 0,
	max_bytes: int = ROW_COUNT_MAX_BYTES,
) -> int | None:
	"""How many rows the artifact holds, or `None` when counting would cost more than it is worth.

	`SELECT COUNT(*)` without a `WHERE` is answered by counting the table's b-tree entries, so it
	does not step the VM and a progress handler cannot interrupt it: on a twenty-gigabyte artifact it
	is minutes of page reads with no way to stop halfway. That is why the bound is the file's size —
	known from the `stat` the scan already made — and not a clock: a count is either started on a file
	small enough to be worth it, or skipped and reported as unknown.
	"""

	if max_bytes and size > max_bytes:
		return None
	try:
		return int(connection.execute(f"SELECT COUNT(*) FROM {ARTIFACT_TABLE}").fetchone()[0])
	except (sqlite3.DatabaseError, TypeError, IndexError):
		return None


def describe(
	path: Path,
	*,
	count_rows: bool = True,
	count_rows_max_bytes: int = ROW_COUNT_MAX_BYTES,
) -> dict[str, Any]:
	"""Say what a file is: a Datavault artifact, another SQLite database, or something else.

	Never raises and never writes. A database that is being copied is reported as `locked` rather
	than as unreadable, because the operator's next action is different: one is "wait", the other is
	"this is not a database".

	`count_rows=False` skips `COUNT(*)`, which walks the table: on a multi-gigabyte artifact on a
	slow disk that single query is the difference between a page that paints and a request that
	times out. The header and the schema — what decides whether the file is readable at all — are
	still read; the ledger counts rows for the files that are new or have changed, and only when the
	count is cheap: `count_rows_max_bytes` bounds it, and a bounded-out count comes back as `None`
	(unknown) rather than as a wrong number.
	"""

	kind, reason, rows, marker, columns = OTHER, None, None, None, 0
	try:
		size = path.stat().st_size
	except OSError:
		size = 0
	if not looks_like_sqlite(path):
		empty = size == 0
		return {
			"kind": OTHER,
			"reason": EMPTY if empty else NOT_SQLITE,
			"rows": None,
			"format": None,
			"columns": 0,
		}
	kind = SQLITE
	try:
		with open_readonly(path) as connection:
			tables = _tables(connection)
			if ARTIFACT_TABLE.casefold() in tables:
				columns = len(_columns(connection, ARTIFACT_TABLE))
				present = _columns(connection, ARTIFACT_TABLE)
				if set(REQUIRED_COLUMNS).issubset(present):
					kind = DATAVAULT
					rows = (
						_row_count(connection, size=size, max_bytes=count_rows_max_bytes)
						if count_rows
						else None
					)
					marker = _format_marker(connection)
				else:
					reason = NOT_DATAVAULT
			else:
				reason = NOT_DATAVAULT
	except sqlite3.OperationalError as error:
		message = str(error).casefold()
		reason = LOCKED if ("locked" in message or "busy" in message) else UNREADABLE
	except sqlite3.DatabaseError:
		reason = UNREADABLE
	except OSError:
		reason = UNREADABLE
	return {"kind": kind, "reason": reason, "rows": rows, "format": marker, "columns": columns}


def scan(
	folder: Any,
	*,
	max_depth: int = DEFAULT_MAX_DEPTH,
	max_files: int = DEFAULT_MAX_FILES,
	extensions: tuple[str, ...] = DEFAULT_EXTENSIONS,
	describe_files: bool = True,
	count_rows: bool = True,
	count_rows_max_bytes: int = ROW_COUNT_MAX_BYTES,
	time_budget: float = 0,
	reuse: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
	"""Walk `folder` and return every file worth showing, newest first.

	`describe_files` skips the header read and the SQLite open, which is what a first paint wants:
	names, sizes, and fingerprints without opening a hundred databases. `count_rows` and
	`time_budget` bound the work further: the first skips `COUNT(*)`, the second stops opening files
	once the budget is spent, so a scan started by a web request returns inside the request's own
	timeout.

	Files are opened *newest first*, and a file the budget did not reach comes back marked
	`deferred` — name, size, and mtime, without a fingerprint and without being described. That
	ordering is what makes a partial scan useful rather than merely shorter: the database that was
	just dropped in is the one it reads, and the rest keep the state the ledger already has until a
	later scan reaches them. A stopped scan says so (`truncated`, `truncated_reason`) instead of
	quietly reporting a folder it did not finish reading.

	`reuse` is what the ledger already knows, keyed by path: when a file's fingerprint and size still
	match the stored row, the file is not opened at all — its stored kind, reason, and row count are
	carried over. A folder nobody touched then costs a stat and two short reads per file, and the
	hundred databases on it stay closed.
	"""

	root = resolve_root(folder)
	started = time.monotonic()
	report: dict[str, Any] = {
		"root": str(root),
		"exists": root.is_dir(),
		"candidates": [],
		"skipped": [],
		"truncated": False,
		"truncated_reason": "",
		"seconds": 0.0,
	}
	if not report["exists"]:
		_report_counts(report)
		return report

	lowered = tuple(extension.casefold() for extension in extensions)
	listed: list[tuple[Path, str, str, os.stat_result]] = []
	for directory, subdirectories, filenames in os.walk(root, followlinks=False):
		depth = len(Path(directory).relative_to(root).parts)
		if depth >= max_depth:
			subdirectories[:] = []
		subdirectories[:] = sorted(
			name
			for name in subdirectories
			if not name.startswith(".") and not (Path(directory) / name).is_symlink()
		)
		for name in sorted(filenames):
			path = Path(directory) / name
			if name.startswith(".") or is_sidecar(name):
				report["skipped"].append({"path": str(path), "reason": LOCKED})
				continue
			if path.is_symlink() or not _inside(root, path):
				report["skipped"].append({"path": str(path), "reason": OUTSIDE_ROOT})
				continue
			if not path.is_file():
				continue
			if len(listed) >= max_files:
				report["truncated"] = True
				report["truncated_reason"] = "files"
				break
			try:
				stat = path.stat()
			except OSError:
				report["skipped"].append({"path": str(path), "reason": UNREADABLE})
				continue
			listed.append((path, name, str(Path(directory).relative_to(root)) if depth else "", stat))

	# Newest first: a scan that runs out of time still covers what just arrived.
	listed.sort(key=lambda item: (-item[3].st_mtime, str(item[0])))
	for path, name, relative, stat in listed:
		candidate = {
			"path": str(path),
			"name": name,
			"folder": relative,
			"suffix": path.suffix.casefold(),
			"size": stat.st_size,
			"modified": stat.st_mtime,
			"fingerprint": "",
			"kind": OTHER,
			"reason": None,
			"rows": None,
			"format": None,
			"columns": 0,
			"deferred": False,
			"cached": False,
		}
		if describe_files and time_budget and time.monotonic() - started >= time_budget:
			candidate["deferred"] = True
			candidate["reason"] = DEFERRED
			report["truncated"] = True
			report["truncated_reason"] = "seconds"
			report["candidates"].append(candidate)
			continue
		candidate["fingerprint"] = quick_fingerprint(path)
		stored = (reuse or {}).get(candidate["path"])
		if describe_files and _unchanged(candidate, stored):
			# The ledger already decided what this file is, and nothing about it moved: do not open it.
			candidate.update(
				{
					"kind": stored.get("kind") or OTHER,
					"reason": stored.get("reason") or None,
					"rows": stored.get("rows_total") or None,
					"cached": True,
				}
			)
		elif describe_files:
			candidate.update(describe(path, count_rows=count_rows, count_rows_max_bytes=count_rows_max_bytes))
		elif candidate["suffix"] not in lowered:
			candidate["reason"] = NOT_SQLITE
		report["candidates"].append(candidate)

	report["seconds"] = round(time.monotonic() - started, 3)
	_report_counts(report)
	return report


def _unchanged(candidate: dict[str, Any], stored: dict[str, Any] | None) -> bool:
	"""True when the stored row already describes this file as it is now."""

	if not stored or not candidate.get("fingerprint"):
		return False
	if stored.get("fingerprint") != candidate["fingerprint"]:
		return False
	if int(stored.get("size") or 0) != int(candidate.get("size") or 0):
		return False
	return bool(stored.get("kind"))


def _report_counts(report: dict[str, Any]) -> None:
	report["counts"] = {
		"files": len(report["candidates"]),
		"deferred": sum(1 for item in report["candidates"] if item.get("deferred")),
		"datavault": sum(1 for item in report["candidates"] if item["kind"] == DATAVAULT),
		"sqlite": sum(1 for item in report["candidates"] if item["kind"] == SQLITE),
		"other": sum(1 for item in report["candidates"] if item["kind"] == OTHER),
		"skipped": len(report["skipped"]),
		"cached": sum(1 for item in report["candidates"] if item.get("cached")),
	}


def is_importable(candidate: dict[str, Any]) -> bool:
	"""True when this candidate is a Datavault artifact this app can read."""

	if candidate.get("kind") != DATAVAULT:
		return False
	marker = candidate.get("format")
	# A missing marker is accepted: artifacts written before the marker existed still import, and
	# the importer checks the columns and the marker itself before reading a row.
	return marker in (None, "", ARTIFACT_FORMAT)
