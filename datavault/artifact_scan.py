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


def _row_count(connection: sqlite3.Connection) -> int | None:
	try:
		return int(connection.execute(f"SELECT COUNT(*) FROM {ARTIFACT_TABLE}").fetchone()[0])
	except (sqlite3.DatabaseError, TypeError, IndexError):
		return None


def describe(path: Path) -> dict[str, Any]:
	"""Say what a file is: a Datavault artifact, another SQLite database, or something else.

	Never raises and never writes. A database that is being copied is reported as `locked` rather
	than as unreadable, because the operator's next action is different: one is "wait", the other is
	"this is not a database".
	"""

	kind, reason, rows, marker, columns = OTHER, None, None, None, 0
	if not looks_like_sqlite(path):
		try:
			empty = path.stat().st_size == 0
		except OSError:
			empty = False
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
					rows = _row_count(connection)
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
) -> dict[str, Any]:
	"""Walk `folder` and return every file worth showing, newest first.

	`describe_files` skips the header read and the SQLite open, which is what a first paint wants:
	names, sizes, and fingerprints without opening a hundred databases.
	"""

	root = resolve_root(folder)
	report: dict[str, Any] = {
		"root": str(root),
		"exists": root.is_dir(),
		"candidates": [],
		"skipped": [],
		"truncated": False,
	}
	if not report["exists"]:
		_report_counts(report)
		return report

	lowered = tuple(extension.casefold() for extension in extensions)
	seen = 0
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
			if seen >= max_files:
				report["truncated"] = True
				break
			seen += 1
			try:
				stat = path.stat()
			except OSError:
				report["skipped"].append({"path": str(path), "reason": UNREADABLE})
				continue
			candidate = {
				"path": str(path),
				"name": name,
				"folder": str(Path(directory).relative_to(root)) if depth else "",
				"suffix": path.suffix.casefold(),
				"size": stat.st_size,
				"modified": stat.st_mtime,
				"fingerprint": quick_fingerprint(path),
				"kind": OTHER,
				"reason": None,
				"rows": None,
				"format": None,
				"columns": 0,
			}
			if describe_files:
				candidate.update(describe(path))
			elif candidate["suffix"] not in lowered:
				candidate["reason"] = NOT_SQLITE
			report["candidates"].append(candidate)

	report["candidates"].sort(key=lambda item: (-item["modified"], item["path"]))
	_report_counts(report)
	return report


def _report_counts(report: dict[str, Any]) -> None:
	report["counts"] = {
		"files": len(report["candidates"]),
		"datavault": sum(1 for item in report["candidates"] if item["kind"] == DATAVAULT),
		"sqlite": sum(1 for item in report["candidates"] if item["kind"] == SQLITE),
		"other": sum(1 for item in report["candidates"] if item["kind"] == OTHER),
		"skipped": len(report["skipped"]),
	}


def is_importable(candidate: dict[str, Any]) -> bool:
	"""True when this candidate is a Datavault artifact this app can read."""

	if candidate.get("kind") != DATAVAULT:
		return False
	marker = candidate.get("format")
	# A missing marker is accepted: artifacts written before the marker existed still import, and
	# the importer checks the columns and the marker itself before reading a row.
	return marker in (None, "", ARTIFACT_FORMAT)
