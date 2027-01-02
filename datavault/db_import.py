"""Whole-database import of the SQLite artifact written by ``datavault organize``.

The spreadsheet path is unchanged: Frappe's Data Import, ``datavault.import_provider``,
and ``datavault.import_runtime`` keep handling Excel and CSV.  A whole-database load
skips the workbook parser and reads the artifact directly, but every row is still
handed to the same ``DatavaultEntryImportProvider.import_row``, so validation, type
inference, value reuse, permission checks, and password handling stay in one place.

Rows are read in ``row_id`` order from a read-only SQLite connection, imported in
bounded batches, and committed once per batch.  One commit per batch keeps finished
rows after a crash, makes ``start_after`` a safe resume point, and means a single bad
row can never stop the batch: it is reported and the next row is attempted.

Long loads are meant to be watched.  Every job has an id and a status record with
rows processed, created, updated, failed, elapsed time, throughput, and an estimate of
the time left; ``list_database_import_jobs`` and ``get_database_import_status`` read
it, and ``bench --site <site> execute`` prints the same dictionary.  A running job can
be paused (it stops after the rows in flight, commits them, and keeps its place),
resumed, cancelled, paced (a rows-per-second ceiling), or asked to retry only the rows
that failed.  The same controls are whitelisted here, so the Desk import page, an API
call, and ``bench --site <site> execute`` all steer one running import.
"""

from __future__ import annotations

import contextlib
import itertools
import os
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

import frappe

from datavault import import_cache, import_capacity
from datavault.api.security import has_permission, is_true, require_authentication, require_permission
from datavault.api.transactions import (
	MAX_ATTEMPTS,
	is_conflict,
	rollback_to_savepoint,
	wait_before_retry,
)
from datavault.datavault_config import PRIMARY_DOCTYPE, DatavaultValidationError
from datavault.db_import_contract import (
	ARTIFACT_COLUMNS,
	ARTIFACT_FORMAT,
	ARTIFACT_TABLE,
	ARTIFACT_VALUE_COLUMNS,
	FORMAT_KEY,
	SKIPPED_TABLE,
	SUMMARY_TABLE,
	missing_columns,
	row_reference,
	row_to_import,
	unsupported_format,
)
from datavault.import_utils import analyze_import_row, complete_import_row
from datavault.translation import _

#: Rows per transaction. Big enough that commits disappear from the profile, small
#: enough that a crash loses little work.
DEFAULT_BATCH_SIZE: int = 500
MAX_BATCH_SIZE: int = 5000

#: Rows the preview/validate step looks at.
DEFAULT_PREVIEW_ROWS: int = 200

#: Failures kept in the status dictionary; ``failed`` is always the real total.
MAX_REPORTED_ROWS: int = 200

#: Row ids kept for "retry the failed rows". 900 stays below SQLite's legacy
#: 999-parameter limit for the reader's IN() filter.
MAX_RETRY_ROWS: int = 900

#: How many distinct failure reasons a job counts separately. A long import fails for a
#: handful of reasons repeated thousands of times, so these counts stay small; anything
#: beyond this is counted together instead of growing the status without bound.
MAX_REPORTED_REASONS: int = 20

#: The bucket for failure reasons beyond ``MAX_REPORTED_REASONS``.
OTHER_REASON: str = "Other reasons"

#: Jobs remembered per user for the Desk import page.
MAX_JOB_HISTORY: int = 20

#: Lanes are the unit of speed: each one is a thread with its own database connection,
#: importing its own slice of the artifact. ``import_capacity`` decides how many fit.
DEFAULT_WORKER_LANES: int = 0

#: How often the supervisor reads the controls and publishes progress while lanes run.
LANE_TICK_SECONDS: float = 0.25

#: How often a lane publishes progress itself, so a wide import is still watchable.
LANE_PUBLISH_SECONDS: float = 1.0

STATUS_TTL_SECONDS: int = 24 * 60 * 60

#: The floor and ceiling of a worker's time budget. A fixed twelve hours killed a real
#: 1.2-million-row import at 74%, so the budget follows the work instead.
MIN_JOB_TIMEOUT_SECONDS: int = 2 * 60 * 60
MAX_JOB_TIMEOUT_SECONDS: int = 48 * 60 * 60

#: The slowest honest rate for planning a budget: a real server measured 24 rows/s with eight
#: lanes. Six times the time those rows would take is a limit nothing healthy can reach, which
#: is the point — the job hands over before it, and the limit is only a backstop.
PLANNING_ROWS_PER_SECOND: float = 24.0

#: How long before the worker's own limit the job stops at a clean boundary and queues a fresh
#: worker to carry on with the same job id.
HANDOVER_SECONDS: int = 300

#: How often one slice may be restarted before the job is called failed. A slice resumes from
#: its own cursor, so an attempt costs the rows it had not committed yet.
LANE_ATTEMPTS: int = 3

#: A running job that has not reported for this long is treated as dead.
STALE_AFTER_SECONDS: int = 180

#: Rows between two control checks, and between two commits while pacing.
CHECKPOINT_ROWS: int = 100

#: Longest sleep in one pacing slice, so pause and cancel stay responsive.
PACING_SLICE_SECONDS: float = 0.25

MAX_ROWS_PER_SECOND: float = 10000.0
MIN_ROWS_PER_SECOND: float = 0.01

# The provider compares these exact Frappe Data Import labels. They must stay equal
# to ``_UPDATE``/``_UPSERT`` in datavault.import_provider; test_db_import asserts it.
INSERT: str = "Insert New Records"
UPDATE: str = "Update Existing Records"
UPSERT: str = "Insert or Update Records"

_IMPORT_TYPES: dict[str, str] = {
	"insert": INSERT,
	"insert new records": INSERT,
	"update": UPDATE,
	"update existing records": UPDATE,
	"upsert": UPSERT,
	"insert or update records": UPSERT,
}

#: Nothing more will run for a job in one of these states.
FINISHED_STATES: tuple[str, ...] = ("completed", "completed_with_errors", "cancelled")
#: A job in one of these states is not executing right now.
STOPPED_STATES: tuple[str, ...] = (*FINISHED_STATES, "paused", "failed")
#: A job in one of these states has a worker or is waiting for one.
ACTIVE_STATES: tuple[str, ...] = ("queued", "running")

#: Exceptions whose messages quote stored text (a duplicate value, a long value).
#: They are ValidationErrors but must never be shown or logged.
_QUOTING_ERRORS: frozenset[str] = frozenset(
	{
		"DuplicateEntryError",
		"UniqueValidationError",
		"IntegrityError",
		"DataError",
		"DataTooLongException",
		"OperationalError",
	}
)


class ArtifactError(frappe.ValidationError):
	"""The artifact is missing, unreadable, or does not match the contract.

	Its message names a path or a column only, so it is safe to show and log.
	"""


def job_timeout_seconds(rows: int = 0) -> int:
	"""Return how long a worker may run for a job of ``rows`` rows.

	Frappe kills a worker that reaches its ``timeout``; a fixed twelve hours killed a real import
	at 74% after ten hours of work. The budget therefore follows the work — six times what the
	rows would take at the slowest rate a real server has shown — between two hours and two days.
	The job itself hands over to a fresh worker ``HANDOVER_SECONDS`` before that, so the limit is
	a backstop rather than the thing that decides.
	"""

	rows = max(0, int(rows or 0))
	estimate = (rows / PLANNING_ROWS_PER_SECOND) * 6 if rows else 0.0
	return int(min(MAX_JOB_TIMEOUT_SECONDS, max(MIN_JOB_TIMEOUT_SECONDS, estimate)))


class ImportIncomplete(frappe.ValidationError):
	"""A job that stopped with slices unfinished, and says which rows those are."""


def _provider():
	"""Return the import provider registered for Datavault Entry.

	Frappe resolves the ``data_import_providers`` hook, so a site that registers a
	replacement provider imports through it as well.
	"""

	from frappe.core.doctype.data_import.import_provider import get_import_provider

	provider = get_import_provider(PRIMARY_DOCTYPE)
	if provider is None:
		frappe.throw(_("Datavault Entry has no registered import provider"), frappe.ValidationError)
	return provider


def _require_import_permission() -> None:
	"""Require what Frappe's Data Import requires, plus the right to change a row.

	The DocType declares ``import``, ``create``, and ``write`` for System Manager, and
	``allow_import`` is set, so ``require_permission`` behaves exactly as the Desk
	import does. An Administrator bypasses the role check, as everywhere in Frappe.
	"""

	require_authentication()
	if not frappe.get_meta(PRIMARY_DOCTYPE).allow_import:
		frappe.throw(_("Data Import is not allowed for {0}").format(PRIMARY_DOCTYPE), frappe.PermissionError)
	require_permission(PRIMARY_DOCTYPE, "import")
	if not (has_permission(PRIMARY_DOCTYPE, "create") or has_permission(PRIMARY_DOCTYPE, "write")):
		frappe.throw(
			_("You do not have permission to create or update {0}").format(PRIMARY_DOCTYPE),
			frappe.PermissionError,
		)


def require_import_permission() -> None:
	"""Public name for the check every import entry point shares.

	`datavault.api.import_queue` imports a folder's worth of artifacts and must ask exactly the
	question a manual import asks; exposing it here keeps that one answer in one place.
	"""

	_require_import_permission()


def _provider_import_type(import_type: Any) -> str:
	"""Return the Frappe label for insert, update, or upsert."""

	label = _IMPORT_TYPES.get(str(import_type or "insert").strip().casefold())
	if not label:
		frappe.throw(_("Invalid Datavault import type"), frappe.ValidationError)
	return label


def _whole_number(value: Any, *, label: str) -> int:
	try:
		number = int(value or 0)
	except (TypeError, ValueError):
		frappe.throw(_("{0} must be a whole number").format(label), frappe.ValidationError)
	if number < 0:
		frappe.throw(_("{0} cannot be negative").format(label), frappe.ValidationError)
	return number


def _batch_size(value: Any) -> int:
	size = _whole_number(value, label=_("Batch size"))
	if not size:
		return DEFAULT_BATCH_SIZE
	return min(size, MAX_BATCH_SIZE)


def _row_limit(value: Any) -> int:
	"""Return a row cap, where 0 means no cap."""

	if value in (None, ""):
		return 0
	return _whole_number(value, label=_("Row limit"))


def _validated_rate(value: Any) -> float:
	"""Return a rows-per-second ceiling, where 0 means no ceiling."""

	if value in (None, "", False):
		return 0.0
	try:
		rate = float(value)
	except (TypeError, ValueError):
		frappe.throw(_("Rows per second must be a number"), frappe.ValidationError)
	if rate < 0:
		frappe.throw(_("Rows per second cannot be negative"), frappe.ValidationError)
	if rate > MAX_ROWS_PER_SECOND:
		frappe.throw(
			_("Set at most {0} rows per second").format(int(MAX_ROWS_PER_SECOND)),
			frappe.ValidationError,
		)
	if 0 < rate < MIN_ROWS_PER_SECOND:
		frappe.throw(
			_("Set at least {0} rows per second, or 0 for no ceiling").format(MIN_ROWS_PER_SECOND),
			frappe.ValidationError,
		)
	return round(rate, 2)


def _validated_lanes(value: Any) -> int:
	"""Return a lane count, where 0 means "measure the server and decide"."""

	if value in (None, "", False):
		return 0
	lanes = _whole_number(value, label=_("Worker lanes"))
	if lanes > import_capacity.MAX_LANES:
		frappe.throw(
			_("Set at most {0} worker lanes").format(import_capacity.MAX_LANES),
			frappe.ValidationError,
		)
	return lanes


def _source_path(source_path: Any) -> str:
	"""Return the artifact's absolute path, after checking that it is a file.

	A path copied from a shell command, a JSON snippet, or a database row often arrives wrapped in
	quotes; resolving that literally turned an absolute path into a relative one and reported a
	file that exists as missing (`sites/"/home/frappe/artifacts/import.sqlite"`). One layer of
	matching quotes and a leading `~` are therefore part of the accepted input.
	"""

	path = str(source_path or "").strip()
	for quote in ('"', "'"):
		if len(path) > 1 and path[0] == quote and path[-1] == quote:
			path = path[1:-1].strip()
	if not path:
		frappe.throw(_("Provide the path of the SQLite artifact"), ArtifactError)
	absolute = os.path.abspath(os.path.expanduser(path))
	if os.path.isdir(absolute):
		frappe.throw(
			_("That path is a directory, not a SQLite artifact: {0}").format(absolute), ArtifactError
		)
	if not os.path.isfile(absolute):
		frappe.throw(_("The SQLite artifact does not exist: {0}").format(absolute), ArtifactError)
	return absolute


def _connect(path: str) -> sqlite3.Connection:
	"""Open the artifact read-only so an import can never modify the CLI's output."""

	connection = sqlite3.connect(f"{Path(path).as_uri()}?mode=ro", uri=True, timeout=10)
	connection.row_factory = sqlite3.Row
	connection.execute("PRAGMA query_only = ON")
	return connection


def _column_info(connection: sqlite3.Connection) -> list[tuple[str, str]]:
	rows = connection.execute(f"PRAGMA table_info('{ARTIFACT_TABLE}')").fetchall()  # nosemgrep
	return [(str(row[1]), str(row[2] or "")) for row in rows]


def _columns(connection: sqlite3.Connection) -> list[str]:
	return [name for name, _declared in _column_info(connection)]


def _table_names(connection: sqlite3.Connection) -> set[str]:
	rows = connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
	return {str(row[0]).casefold() for row in rows}


def _summary(connection: sqlite3.Connection) -> dict[str, Any]:
	"""Return the organizer's own audit key/values, which hold counts and names only."""

	if SUMMARY_TABLE.casefold() not in _table_names(connection):
		return {}
	try:
		rows = connection.execute(f"SELECT key, value FROM {SUMMARY_TABLE}").fetchall()  # nosemgrep
	except sqlite3.DatabaseError:
		return {}
	summary: dict[str, Any] = {}
	for key, value in rows:
		text = "" if value is None else str(value)
		# Counts arrive as text; a person reading the page wants a number.
		summary[str(key)] = int(text) if text.isdigit() else text
	return summary


def _skipped_reasons(connection: sqlite3.Connection) -> dict[str, int]:
	"""Return how many records the organizer could not turn into a row, by reason."""

	if SKIPPED_TABLE.casefold() not in _table_names(connection):
		return {}
	try:
		rows = connection.execute(
			f"SELECT reason, COUNT(*) FROM {SKIPPED_TABLE} GROUP BY reason ORDER BY reason"  # nosemgrep
		).fetchall()
	except sqlite3.DatabaseError:
		return {}
	return {str(reason): int(count or 0) for reason, count in rows}


def _require_format(connection: sqlite3.Connection) -> None:
	"""Refuse an artifact whose format marker this reader does not know."""

	found = unsupported_format(_summary(connection).get(FORMAT_KEY))
	if found:
		frappe.throw(
			_("This artifact is format {0}; this app reads {1}").format(found, ARTIFACT_FORMAT),
			ArtifactError,
		)


def _require_columns(connection: sqlite3.Connection) -> None:
	info = _column_info(connection)
	columns = [name for name, _declared in info]
	if not columns:
		frappe.throw(_("The artifact has no {0} table").format(ARTIFACT_TABLE), ArtifactError)
	missing = missing_columns(columns)
	if missing:
		frappe.throw(_("The artifact is missing columns: {0}").format(", ".join(missing)), ArtifactError)
	for name, declared in info:
		# Order and resume compare row_id in SQL, so text would sort "10" before "9".
		if name.casefold() == "row_id" and any(
			token in declared.upper() for token in ("TEXT", "CHAR", "CLOB")
		):
			frappe.throw(
				_("The artifact's row_id column must be an integer, not {0}").format(declared),
				ArtifactError,
			)


def _row_filter(row_ids: Sequence[int] | None) -> tuple[str, list[int]]:
	"""Return the SQL fragment and bound values that restrict a run to some rows."""

	if not row_ids:
		return "", []
	placeholders = ", ".join("?" for _ in row_ids)
	return f" AND row_id IN ({placeholders})", [int(row_id) for row_id in row_ids]


def _stream_rows(
	connection: sqlite3.Connection,
	after_row_id: int,
	batch_size: int,
	limit: int,
	row_ids: Sequence[int] | None = None,
	until_row_id: int | None = None,
) -> Iterator[Mapping[str, Any]]:
	"""Yield rows after ``after_row_id`` in ``row_id`` order, one batch at a time.

	``until_row_id`` closes the range at the top: it is the boundary of the next lane's
	slice, so two lanes never import the same row.
	"""

	# Only module constants are interpolated; the cursor value stays bound.
	select = ", ".join(f'"{column}"' for column in ARTIFACT_COLUMNS)
	restriction, values = _row_filter(row_ids)
	ceiling = "" if until_row_id is None else " AND row_id <= ?"
	bound = [] if until_row_id is None else [int(until_row_id)]
	sql = (
		f"SELECT {select} FROM {ARTIFACT_TABLE} WHERE row_id > ?{restriction}{ceiling} "
		"ORDER BY row_id"
	)  # nosemgrep
	cursor = connection.execute(sql, (int(after_row_id or 0), *values, *bound))
	remaining = limit
	while True:
		size = batch_size if not remaining else min(batch_size, remaining)
		rows = cursor.fetchmany(size)
		if not rows:
			return
		for row in rows:
			yield dict(row)
		if remaining:
			remaining -= len(rows)
			if remaining <= 0:
				return


def _count_rows(
	connection: sqlite3.Connection,
	after_row_id: int,
	limit: int,
	row_ids: Sequence[int] | None = None,
) -> int:
	restriction, values = _row_filter(row_ids)
	sql = f"SELECT COUNT(*) FROM {ARTIFACT_TABLE} WHERE row_id > ?{restriction}"  # nosemgrep
	total = int(connection.execute(sql, (int(after_row_id or 0), *values)).fetchone()[0] or 0)
	return min(total, limit) if limit else total


def iter_artifact_rows(
	source_path: str,
	*,
	after_row_id: int = 0,
	batch_size: int = DEFAULT_BATCH_SIZE,
	limit: int = 0,
) -> Iterator[Mapping[str, Any]]:
	"""Yield the artifact's rows without importing them.

	The connection is read-only, the order is ``row_id``, and only one batch is held
	in memory at a time.
	"""

	path = _source_path(source_path)
	with contextlib.closing(_connect(path)) as connection:
		_require_columns(connection)
		_require_format(connection)
		yield from _stream_rows(
			connection,
			_whole_number(after_row_id, label=_("Start row id")),
			_batch_size(batch_size),
			_row_limit(limit),
		)


def artifact_summary(source_path: str) -> dict[str, Any]:
	"""Describe the artifact without reading a single stored value."""

	path = _source_path(source_path)
	try:
		with contextlib.closing(_connect(path)) as connection:
			_require_columns(connection)
			_require_format(connection)
			columns = _columns(connection)
			row = connection.execute(
				f"SELECT COUNT(*) AS rows, MIN(row_id) AS first_row_id, MAX(row_id) AS last_row_id "  # nosemgrep
				f"FROM {ARTIFACT_TABLE}"
			).fetchone()
			summary = _summary(connection)
			skipped = _skipped_reasons(connection)
	except sqlite3.DatabaseError as exc:
		raise _artifact_error(exc) from None
	return {
		"table": ARTIFACT_TABLE,
		"rows": int(row["rows"] or 0),
		"first_row_id": row["first_row_id"],
		"last_row_id": row["last_row_id"],
		"columns": columns,
		"value_columns": list(ARTIFACT_VALUE_COLUMNS),
		# What the organizer recorded, so a run can be audited without opening the file.
		"format": str(summary.get(FORMAT_KEY) or ""),
		"summary": summary,
		"skipped": {"total": sum(skipped.values()), "reasons": skipped},
	}


def _artifact_error(exc: sqlite3.DatabaseError) -> ArtifactError:
	"""Explain why the file cannot be read, without quoting anything stored in it.

	A copy still in flight, a file on a busy share, and a file that is not SQLite all
	reach the reader as a ``DatabaseError``; saying "not a readable database" for a
	locked file sends an operator looking for the wrong problem.
	"""

	text = str(exc).casefold()
	if "locked" in text or "busy" in text:
		return ArtifactError(_("The artifact is locked by another process; try again once it is free"))
	return ArtifactError(_("The artifact is not a readable SQLite database"))


def _safe_error(exc: BaseException) -> str:
	"""Describe a failure without repeating a stored value.

	The provider composes its validation messages from field labels and type names, so
	those are shown. Everything else, including the database errors that quote a value,
	is reported by class name only.
	"""

	if isinstance(exc, DatavaultValidationError):
		return str(exc)
	if isinstance(exc, frappe.ValidationError) and not _quotes_stored_text(exc):
		return str(exc)
	return type(exc).__name__


def _quotes_stored_text(exc: BaseException) -> bool:
	return any(cls.__name__ in _QUOTING_ERRORS for cls in type(exc).__mro__)


def _is_job_timeout(exc: BaseException) -> bool:
	try:
		from rq.timeouts import JobTimeoutException
	except ImportError:
		return False
	return isinstance(exc, JobTimeoutException)


def _fatal_shard_error(exc: BaseException) -> bool:
	"""Whether retrying a slice cannot help: the artifact, or the right to read it, is gone."""

	if isinstance(exc, (ArtifactError, sqlite3.DatabaseError, frappe.PermissionError)):
		return True
	# PostgreSQL's "insufficient privilege", raised as a plain database error.
	return getattr(exc, "pgcode", None) == "42501"


def _deadline_passed(status: Mapping[str, Any]) -> bool:
	"""Whether this worker has reached the moment it must hand the job over."""

	deadline = float(status.get("deadline_at") or 0)
	return bool(deadline) and time.time() >= deadline


def _set_deadline(status: dict[str, Any], total: int = 0) -> int:
	"""Mark when this worker must hand the job over, keeping time to hand it over."""

	rows = int(total or status.get("total") or 0)
	budget = job_timeout_seconds(rows)
	status["budget_seconds"] = budget
	status["deadline_at"] = int(time.time()) + max(60, budget - HANDOVER_SECONDS)
	return int(status["deadline_at"])


def _incomplete_message(unfinished: Sequence[Mapping[str, Any]], shards: int) -> str:
	"""Name the rows a job did not reach, so a resume is an informed decision."""

	ranges = ", ".join(
		f"{int(shard.get('first_row_id') or 0) + 1}-{shard.get('end_row_id') or 'the end'}"
		for shard in unfinished
	)
	reason = str(unfinished[0].get("error") or "").strip() or "no reason was recorded"
	return _(
		"The import stopped with {0} of {1} slices unfinished (rows {2}): {3}. "
		"Everything those slices imported is committed; resuming the job continues from there."
	).format(len(unfinished), shards or len(unfinished), ranges, reason)


def _cache_key(job_id: str, suffix: str = "status") -> str:
	return f"datavault:db-import:{frappe.session.user}:{job_id}:{suffix}"


def _jobs_key() -> str:
	return f"datavault:db-import:{frappe.session.user}:jobs"


def _job_name(job_id: Any) -> str:
	"""Return a cleaned job id, or fail open with a clear message."""

	name = str(job_id or "").strip()
	if not name:
		frappe.throw(_("Provide the import job id"), frappe.ValidationError)
	return name


def _set_status(job_id: str, status: dict[str, Any]) -> None:
	# The timestamp is the heartbeat a reader falls back to when no worker is running.
	status["updated_at"] = int(time.time())
	frappe.cache().set_value(_cache_key(job_id), status, expires_in_sec=STATUS_TTL_SECONDS)


def _beat(job_id: str | None) -> None:
	"""Record that a live worker is still working, cheaply enough to do often."""

	if not job_id:
		return
	frappe.cache().set_value(
		_cache_key(job_id, "heartbeat"), int(time.time()), expires_in_sec=STATUS_TTL_SECONDS
	)


def _heartbeat(job_id: str) -> float:
	value = frappe.cache().get_value(_cache_key(job_id, "heartbeat"))
	try:
		return float(value or 0)
	except (TypeError, ValueError):
		return 0.0


def _abandoned(job_id: str, status: Mapping[str, Any]) -> bool:
	"""Whether the worker that owned this job has stopped reporting.

	A worker that is killed outright — by its own timeout, by a restart, by the OOM killer — leaves
	a job that says ``running`` forever, and every button refuses to touch it. The heartbeat is what
	separates "still working" from "gone": a real import sat at 74% with two frozen lanes and no way
	to take it over.
	"""

	if status.get("state") not in ACTIVE_STATES:
		return False
	last = max(_heartbeat(job_id), float(status.get("updated_at") or 0))
	return time.time() - last > STALE_AFTER_SECONDS


def _remember_job(job_id: str | None) -> None:
	"""Keep the newest job ids for the Desk import page, newest first."""

	if not job_id:
		return
	recent = [name for name in (frappe.cache().get_value(_jobs_key()) or []) if name != job_id]
	recent.insert(0, job_id)
	frappe.cache().set_value(_jobs_key(), recent[:MAX_JOB_HISTORY], expires_in_sec=STATUS_TTL_SECONDS)


def _stored_status(job_id: Any) -> dict[str, Any] | None:
	name = str(job_id or "").strip()
	if not name:
		return None
	status = frappe.cache().get_value(_cache_key(name))
	return status if isinstance(status, dict) else None


def _require_status(job_id: Any) -> dict[str, Any]:
	"""Return a job's stored status, or fail closed."""

	status = _stored_status(job_id)
	if status is None:
		frappe.throw(_("Database import status was not found"), frappe.NotFoundError)
	return status


def _control(job_id: str | None) -> dict[str, Any]:
	"""Return the requested controls for a job (pause, cancel, pacing)."""

	if not job_id:
		return {}
	control = frappe.cache().get_value(_cache_key(job_id, "control"))
	return control if isinstance(control, dict) else {}


def _set_control(job_id: str, **changes: Any) -> dict[str, Any]:
	control = dict(_control(job_id))
	control.update(changes)
	frappe.cache().set_value(_cache_key(job_id, "control"), control, expires_in_sec=STATUS_TTL_SECONDS)
	return control


def _decision(control: Mapping[str, Any]) -> str:
	if control.get("cancel"):
		return "cancel"
	if control.get("pause"):
		return "pause"
	return "run"


def _control_decision(job_id: str | None) -> str:
	return _decision(_control(job_id))


def _rate(control: Mapping[str, Any]) -> float:
	"""Return the pace a control record asks for, where 0 means as fast as possible."""

	try:
		rate = float(control.get("rows_per_second") or 0)
	except (TypeError, ValueError):
		return 0.0
	return max(0.0, min(rate, MAX_ROWS_PER_SECOND))


def _new_status(
	job_id: str | None,
	source_path: str,
	import_type: str,
	dry_run: bool,
	start_after: int,
	state: str = "running",
) -> dict[str, Any]:
	return {
		"job_id": job_id,
		"state": state,
		"dry_run": dry_run,
		"import_type": import_type,
		"source_path": source_path,
		"batch_size": 0,
		"row_limit": 0,
		"start_row_id": start_after,
		"last_row_id": start_after,
		"total": 0,
		"processed": 0,
		"created": 0,
		"updated": 0,
		"failed": 0,
		# Only MAX_REPORTED_ROWS failures are kept; ``failed`` is the real total.
		"failures": [],
		# Every failure is counted by its reason, so 69 identical rows read as one line.
		"failure_reasons": {},
		# Only MAX_RETRY_ROWS ids are kept, for retry_failed_database_import.
		"failed_row_ids": [],
		# Set for a job that only visits the rows that failed before.
		"row_ids": [],
		"retry_of": None,
		"validation": {"warnings": 0, "samples": []},
		# How many lanes to run, whether that number was chosen or asked for, and what
		# the server looked like when it was chosen.
		"worker_lanes": 1,
		"auto_lanes": True,
		"capacity": {},
		# The slices of the artifact, one per lane. Their cursors are what a resume
		# continues from, so they outlive a pause.
		"shards": [],
		# The clock stops while a job is paused, so elapsed time is time spent working.
		"elapsed_before": 0.0,
		"active_since": None,
		"started_at": None,
		"updated_at": int(time.time()),
		"paused_at": None,
		# When this worker hands over, and how often that has happened.
		"deadline_at": None,
		"budget_seconds": 0,
		"handovers": 0,
		"handover_at": None,
		"cancelled_at": None,
		"finished_at": None,
		"error": None,
	}


def _start_clock(status: dict[str, Any], start_row_id: int) -> None:
	now = time.time()
	if not status.get("started_at"):
		status["started_at"] = int(now)
	status["state"] = "running"
	status["active_since"] = now
	status["last_row_id"] = max(int(status.get("last_row_id") or 0), int(start_row_id or 0))


def _stop_clock(status: dict[str, Any]) -> None:
	active_since = status.get("active_since")
	if not active_since:
		status["active_since"] = None
		return
	status["elapsed_before"] = float(status.get("elapsed_before") or 0) + max(
		0.0, time.time() - float(active_since)
	)
	status["active_since"] = None


def _elapsed(status: Mapping[str, Any], now: float | None = None) -> float:
	"""Return the seconds this job has spent working, excluding paused time."""

	now = time.time() if now is None else now
	elapsed = float(status.get("elapsed_before") or 0)
	active_since = status.get("active_since")
	if active_since:
		elapsed += max(0.0, now - float(active_since))
	return elapsed


def _progress(status: Mapping[str, Any], now: float | None = None) -> dict[str, Any]:
	"""Return what a person watches: how far, how long, how fast, how much is left."""

	processed = int(status.get("processed") or 0)
	total = int(status.get("total") or 0)
	remaining = max(0, total - processed)
	elapsed = _elapsed(status, now)
	rate = processed / elapsed if elapsed > 0 else 0.0
	if remaining > 0:
		eta = remaining / rate if rate > 0 else None
	else:
		eta = 0.0
	if total:
		percent = 100.0 * processed / total
	elif status.get("state") in FINISHED_STATES:
		percent = 100.0
	else:
		percent = 0.0
	return {
		"processed": processed,
		"total": total,
		"remaining": remaining,
		"percent": round(min(percent, 100.0), 1),
		"elapsed_seconds": round(elapsed, 1),
		"rows_per_second": round(rate, 2),
		"eta_seconds": None if eta is None else round(eta, 1),
	}


def _status_snapshot(job_id: str | None, status: Mapping[str, Any]) -> dict[str, Any]:
	"""Return a status dictionary fit for a reader: counters, clock, and controls."""

	snapshot = dict(status)
	snapshot.update(_progress(status))
	snapshot.pop("elapsed_before", None)
	snapshot.pop("active_since", None)
	snapshot["row_filter_count"] = len(status.get("row_ids") or [])
	snapshot.pop("row_ids", None)
	snapshot["retryable_failures"] = len(status.get("failed_row_ids") or [])
	snapshot.pop("failed_row_ids", None)
	snapshot["failures"] = list(status.get("failures") or [])
	snapshot["failure_reasons"] = [
		{"reason": reason, "count": count}
		for reason, count in sorted(
			(status.get("failure_reasons") or {}).items(), key=lambda item: (-item[1], item[0])
		)
	]
	snapshot["worker_lanes"] = int(status.get("worker_lanes") or 1)
	# How long this worker may run, when it must hand over, and how often it already has.
	snapshot["budget_seconds"] = int(status.get("budget_seconds") or 0)
	snapshot["deadline_at"] = int(status.get("deadline_at") or 0)
	snapshot["handovers"] = int(status.get("handovers") or 0)
	snapshot["handover_at"] = status.get("handover_at")
	# The rows a job that stopped early has left, so the page can name them.
	snapshot["unfinished_slices"] = sum(1 for shard in status.get("shards") or [] if not _shard_done(shard))
	snapshot["unfinished_rows"] = sum(
		max(0, int(shard.get("rows") or 0) - int(shard.get("processed") or 0))
		for shard in status.get("shards") or []
		if not _shard_done(shard)
	)
	snapshot["auto_lanes"] = bool(status.get("auto_lanes", True))
	snapshot["capacity"] = dict(status.get("capacity") or {})
	# One entry per lane, for the page's lane strip: how far each slice has come.
	snapshot["lanes"] = [
		{
			"index": int(shard.get("index") or 0),
			"state": shard.get("state") or "pending",
			"rows": int(shard.get("rows") or 0),
			"processed": int(shard.get("processed") or 0),
			"created": int(shard.get("created") or 0),
			"updated": int(shard.get("updated") or 0),
			"failed": int(shard.get("failed") or 0),
			"first_row_id": int(shard.get("first_row_id") or 0),
			"last_row_id": int(shard.get("last_row_id") or 0),
			"end_row_id": shard.get("end_row_id"),
		}
		for shard in status.get("shards") or []
	]
	snapshot.pop("shards", None)
	control = _control(job_id)
	snapshot["pause_requested"] = bool(control.get("pause"))
	snapshot["cancel_requested"] = bool(control.get("cancel"))
	snapshot["target_rows_per_second"] = _rate(control)
	heartbeat = _heartbeat(job_id) if job_id else 0
	snapshot["heartbeat_at"] = int(heartbeat or status.get("updated_at") or 0)
	snapshot["is_stale"] = bool(
		status.get("state") in ACTIVE_STATES
		and time.time() - float(snapshot["heartbeat_at"] or 0) > STALE_AFTER_SECONDS
	)
	return snapshot


def _record_failures(
	status: dict[str, Any],
	failures: Sequence[dict[str, Any]],
	reasons: Mapping[str, int] | None = None,
) -> None:
	room = MAX_REPORTED_ROWS - len(status["failures"])
	if room > 0:
		status["failures"].extend(failures[:room])
	counts = status.setdefault("failure_reasons", {})
	# A batch counts every failed row, which may be far more rows than the failures kept
	# above, so the totals come from ``reasons`` and never from the retained samples.
	for message, count in (reasons or {}).items():
		if message in counts:
			counts[message] += count
		elif len(counts) < MAX_REPORTED_REASONS:
			counts[message] = count
		else:
			counts[OTHER_REASON] = counts.get(OTHER_REASON, 0) + count
	retryable = status.setdefault("failed_row_ids", [])
	for failure in failures:
		row_id = failure.get("row_id")
		if not isinstance(row_id, int) or row_id in retryable:
			continue
		if len(retryable) < MAX_RETRY_ROWS:
			retryable.append(row_id)


#: Exceptions that mean "another transaction created this value first", by class name.
_SHARED_VALUE_ERRORS: frozenset[str] = frozenset(
	{"DuplicateEntryError", "UniqueValidationError", "IntegrityError"}
)


def _is_shared_value_error(exc: BaseException) -> bool:
	""" "Return whether another transaction won the race for a value this row writes."""

	if any(cls.__name__ in _SHARED_VALUE_ERRORS for cls in type(exc).__mro__):
		return True
	# PostgreSQL says it with SQLSTATE 23505 rather than an exception class.
	return getattr(exc, "pgcode", None) == "23505"


def _retry_shared_value(provider, importer, row: Mapping[str, Any], exc: BaseException) -> str | None:
	"""Try a row once more after a duplicate-key failure, and return what it did.

	Two lanes can pass the provider's "does this value already exist?" lookup at the same
	instant and then race to create it. The loser gets a duplicate-key error even though
	the row now has a perfectly good target, so one short retry — with the other lane's
	commit visible — turns a lost race into the update it should have been. An ``insert``
	import is not retried: there, a row that already exists must be refused.
	"""

	if not _is_shared_value_error(exc) or importer.get("import_type") == INSERT:
		return None
	wait_before_retry(0)
	savepoint = f"datavault_db_import_{frappe.generate_hash(length=8)}"
	frappe.db.savepoint(savepoint)
	try:
		_document, action = provider.import_row(importer, row_to_import(row))
		frappe.db.release_savepoint(savepoint)
	except Exception as again:
		rollback_to_savepoint(savepoint, again)
		if is_conflict(again) or _is_job_timeout(again):
			raise
		return None
	return action


def _prefetch(provider, payloads: Sequence[Mapping[str, Any]]) -> None:
	"""Warm the lane's lookup cache for a whole batch, and never fail the batch doing it."""

	prefetch = getattr(provider, "prefetch_rows", None)
	if prefetch is None:
		return
	try:
		prefetch(payloads)
	except Exception as exc:
		# A prefetch is an optimisation; if it cannot run, every row still gets its own
		# lookup and the import is exactly as correct as it was before.
		frappe.logger("datavault.db_import").warning(
			f"Datavault database import prefetch skipped: {type(exc).__name__}"
		)


def _import_batch(provider, importer, rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
	"""Import one batch, isolating a failing row behind its own savepoint.

	Three things keep a batch cheap. Its values are resolved with one query per field before the
	first row is written. The savepoint is one name, re-taken per row rather than a fresh name per
	row (a savepoint of the same name replaces the previous one on both MariaDB and PostgreSQL),
	so a row that fails costs a ``ROLLBACK TO`` and nothing else — and no ``RELEASE`` round trip is
	paid for the rows that succeeded, because the commit at the end of the batch frees them all.
	"""

	from frappe.core.doctype.data_import.importer import ACTION_UPDATE

	result: dict[str, Any] = {
		"created": 0,
		"updated": 0,
		"failed": 0,
		"failures": [],
		"reasons": {},
	}
	payloads = [row_to_import(row) for row in rows]
	_prefetch(provider, payloads)
	savepoint = f"datavault_db_import_{frappe.generate_hash(length=8)}"
	for row, payload in zip(rows, payloads, strict=True):
		reference = row_reference(row)
		frappe.db.savepoint(savepoint)
		try:
			_document, action = provider.import_row(importer, payload)
		except Exception as exc:
			# A failed statement aborts a PostgreSQL transaction. Undo this row only,
			# the way _save_entry does, so the rest of the batch is still committed.
			rollback_to_savepoint(savepoint, exc)
			if is_conflict(exc) or _is_job_timeout(exc):
				# The database may have discarded earlier rows of this batch too.
				raise
			# A row that lost a race for a shared value is tried once more before it is
			# called a failure; with lanes, that race is normal rather than exceptional.
			action = _retry_shared_value(provider, importer, row, exc)
			if action is not None:
				if action == ACTION_UPDATE:
					result["updated"] += 1
				else:
					result["created"] += 1
				continue
			# The exception type is safe to log; its text could contain a value.
			frappe.logger("datavault.db_import").warning(
				f"Datavault database import row {reference['row_id']} failed: {type(exc).__name__}"
			)
			result["failed"] += 1
			message = _safe_error(exc)
			result["reasons"][message] = result["reasons"].get(message, 0) + 1
			if len(result["failures"]) < MAX_REPORTED_ROWS:
				result["failures"].append({**reference, "error": message})
			continue
		if action == ACTION_UPDATE:
			result["updated"] += 1
		else:
			result["created"] += 1
	return result


def _run_write_batch(
	provider, importer, rows: Sequence[Mapping[str, Any]], job_id: str | None
) -> dict[str, Any]:
	"""Import and commit one batch, repeating it after a concurrent transaction wins.

	The provider saves through ``run_with_retry``, which repeats only while the caller
	owns the transaction. Once this batch's first row is written the import owns it, so
	a conflict surfaces here instead: this loop rolls the batch back and replays it in a
	fresh transaction, the way the bulk API does. A deadlock may have discarded this
	batch's earlier rows as well, which is why the whole batch is repeated and why a
	batch is committed on its own.
	"""

	for attempt in range(MAX_ATTEMPTS):
		try:
			result = _import_batch(provider, importer, rows)
			# The import owns its transaction and commits per batch, exactly as the
			# bulk API does; a resume with start_after skips these rows.
			frappe.db.commit()  # nosemgrep
		except Exception as exc:
			if not is_conflict(exc):
				raise
			frappe.db.rollback()
			wait_before_retry(attempt)
		else:
			return result
	frappe.logger("datavault.db_import").warning(
		f"Datavault database import batch of job {job_id or 'inline'} failed: repeated transaction conflicts"
	)
	conflict = _("Another transaction changed this entry at the same moment")
	return {
		"created": 0,
		"updated": 0,
		"failed": len(rows),
		"reasons": {conflict: len(rows)},
		"failures": [{**row_reference(row), "error": conflict} for row in rows[:MAX_REPORTED_ROWS]],
	}


def _plan_row(provider, row: Mapping[str, Any], import_type: str) -> tuple[str | None, str | None]:
	"""Return the action ``import_row`` would take, and a safe failure message.

	Nothing is written. The update target comes from the provider's own lookup, which
	uses ``frappe.get_list`` and never creates a value, and the row analysis is the
	same function the provider's ``validate`` calls.
	"""

	data = row_to_import(row)
	partial = import_type in (UPDATE, UPSERT)
	try:
		target = None
		if partial:
			find_target = getattr(provider, "_find_target", None)
			if find_target is None:
				return None, _("This import provider cannot preview an update")
			target = find_target(data, allow_missing=import_type == UPSERT)
		if target:
			analysis = analyze_import_row(data, partial=True)
			complete_import_row(analysis, target.get("type"), target.get("stored_fields") or set())
		else:
			analysis = analyze_import_row(data)
			if (
				import_type == INSERT
				and analysis.entry_name
				and frappe.db.exists(PRIMARY_DOCTYPE, analysis.entry_name)
			):
				return None, _("Entry {0} already exists; use an update import to change it").format(
					analysis.entry_name
				)
		if analysis.errors:
			return None, "; ".join(analysis.errors)
		if not analysis.combination_type:
			return None, _("Could not determine a Datavault type")
	except Exception as exc:
		return None, _safe_error(exc)
	return ("update" if target else "create"), None


def _plan_batch(provider, rows: Sequence[Mapping[str, Any]], import_type: str) -> dict[str, Any]:
	result: dict[str, Any] = {
		"created": 0,
		"updated": 0,
		"failed": 0,
		"failures": [],
		"reasons": {},
	}
	for row in rows:
		action, message = _plan_row(provider, row, import_type)
		if message:
			result["failed"] += 1
			result["reasons"][message] = result["reasons"].get(message, 0) + 1
			if len(result["failures"]) < MAX_REPORTED_ROWS:
				result["failures"].append({**row_reference(row), "error": message})
		elif action == "update":
			result["updated"] += 1
		else:
			result["created"] += 1
	return result


def _cell(value: Any) -> Any:
	if value is None:
		return ""
	if isinstance(value, bytes):
		return value.decode("utf-8", "replace")
	return value


def _import_file_shim(rows: Sequence[Mapping[str, Any]], import_type: str) -> Any:
	"""Present artifact rows in the parsed-file shape the provider's ``validate`` reads.

	Only provider fieldnames are offered as columns, so provenance columns cannot be
	reported as unsupported.
	"""

	fields = [
		("type", "type"),
		("naming_series", "naming_series"),
		("entry_name", "entry_id"),
		*((column, column) for column in ARTIFACT_VALUE_COLUMNS),
	]
	columns = [
		frappe._dict(
			header_title=column,
			index=index,
			map_to_field=True,
			skip_import=False,
			df=frappe._dict(fieldname=fieldname, label=column, fieldtype="Data"),
		)
		for index, (fieldname, column) in enumerate(fields)
	]
	data = [
		frappe._dict(
			row_number=row_reference(row)["row_id"],
			data=[_cell(row.get(column)) for _fieldname, column in fields],
		)
		for row in rows
	]
	return frappe._dict(
		import_type=import_type,
		header=frappe._dict(columns=columns),
		data=data,
	)


def _validate_rows(provider, rows: Sequence[Mapping[str, Any]], import_type: str) -> dict[str, Any]:
	"""Run the provider's preview validation, which never writes."""

	if not rows:
		return {"warnings": 0, "samples": []}
	warnings = provider.validate(_import_file_shim(rows, import_type)) or []
	samples = [
		{"row": warning.get("row"), "message": warning.get("message")}
		for warning in warnings[:MAX_REPORTED_ROWS]
	]
	return {"warnings": len(warnings), "samples": samples}


def _import_rows(
	provider,
	importer,
	rows: Sequence[Mapping[str, Any]],
	dry_run: bool,
	job_id: str | None,
) -> dict[str, Any]:
	"""Import, or plan, one batch and return what it did.

	Nothing is published here: a lane holds the books for its own batch, and the caller
	decides when the result becomes part of the job's status.
	"""

	if dry_run:
		result = _plan_batch(provider, rows, importer.import_type)
		# Dry run still exercises the provider's own preview warnings, in memory.
		result["validation"] = _validate_rows(provider, rows, importer.import_type)
	else:
		result = _run_write_batch(provider, importer, rows, job_id)
		result["validation"] = None
	return result


def _apply_result(
	status: dict[str, Any], rows: Sequence[Mapping[str, Any]], result: Mapping[str, Any]
) -> None:
	"""Add one batch's outcome to a status dictionary.

	The caller owns the lock when several lanes share the status.
	"""

	validation = result.get("validation")
	if validation:
		status["validation"]["warnings"] += validation["warnings"]
		room = MAX_REPORTED_ROWS - len(status["validation"]["samples"])
		if room > 0:
			status["validation"]["samples"].extend(validation["samples"][:room])
	for key in ("created", "updated", "failed"):
		status[key] += result[key]
	_record_failures(status, result["failures"], result.get("reasons"))
	status["processed"] += len(rows)
	if rows:
		status["last_row_id"] = row_reference(rows[-1])["row_id"]


def _run_batch(
	provider,
	importer,
	rows: Sequence[Mapping[str, Any]],
	status: dict[str, Any],
	dry_run: bool,
	job_id: str | None,
) -> None:
	result = _import_rows(provider, importer, rows, dry_run, job_id)
	_apply_result(status, rows, result)
	_beat(job_id)
	if job_id:
		_set_status(job_id, status)


def _shard(index: int, first_row_id: int, end_row_id: int | None, row_ids: Sequence[int] = ()) -> dict:
	"""Return one lane's slice of the artifact, and the cursor it resumes from."""

	ids = [int(row_id) for row_id in row_ids]
	return {
		"index": index,
		"first_row_id": int(first_row_id or 0),
		# ``None`` means "to the end", which is only true for the last slice.
		"end_row_id": None if end_row_id is None else int(end_row_id),
		"last_row_id": int(first_row_id or 0),
		"row_ids": ids,
		"cursor": 0,
		"rows": len(ids) if ids else 0,
		"processed": 0,
		"created": 0,
		"updated": 0,
		"failed": 0,
		"state": "pending",
		# How many times a lane has been restarted on this slice, and why it last gave up.
		"attempts": 0,
		"error": None,
	}


def _shard_done(shard: Mapping[str, Any]) -> bool:
	"""Return whether a lane has nothing left to do."""

	if shard.get("row_ids"):
		return int(shard.get("cursor") or 0) >= len(shard["row_ids"])
	return shard.get("state") == "done"


def _count_range(connection: sqlite3.Connection, first_row_id: int, end_row_id: int | None) -> int:
	"""Return how many rows a slice holds, which is what its progress is measured against."""

	ceiling = "" if end_row_id is None else " AND row_id <= ?"
	bound = () if end_row_id is None else (int(end_row_id),)
	sql = f"SELECT COUNT(*) FROM {ARTIFACT_TABLE} WHERE row_id > ?{ceiling}"  # nosemgrep
	return int(connection.execute(sql, (int(first_row_id or 0), *bound)).fetchone()[0] or 0)


def _split_evenly(values: Sequence[int], parts: int) -> list[list[int]]:
	"""Split a list into at most ``parts`` contiguous chunks, as evenly as possible."""

	size = len(values)
	if not size:
		return []
	parts = max(1, min(parts, size))
	step = size / parts
	chunks = []
	for index in range(parts):
		start = round(step * index)
		stop = size if index == parts - 1 else round(step * (index + 1))
		if stop > start:
			chunks.append(list(values[start:stop]))
	return chunks


def _plan_shards(
	connection: sqlite3.Connection,
	start_after: int,
	limit: int,
	row_ids: Sequence[int] | None,
	lanes: int,
) -> list[dict]:
	"""Cut a job's rows into one contiguous slice per lane.

	The slices are separated by ``row_id`` boundaries found with ``OFFSET``, so no row
	can belong to two lanes and a lane's own cursor is a complete description of what
	it has done. A retry job carries an explicit list of row ids instead of a range,
	which is split the same way.
	"""

	lanes = max(1, min(int(lanes or 1), import_capacity.MAX_LANES))
	if row_ids:
		return [
			_shard(index, 0, None, chunk)
			for index, chunk in enumerate(_split_evenly([int(row_id) for row_id in row_ids], lanes))
		]
	total = _count_rows(connection, start_after, limit, None)
	if total <= 0:
		return [_shard(0, start_after, None)]
	step = total / lanes
	edges: list[int] = [int(start_after or 0)]
	sql = (
		f"SELECT row_id FROM {ARTIFACT_TABLE} WHERE row_id > ? ORDER BY row_id LIMIT 1 OFFSET ?"  # nosemgrep
	)
	for index in range(1, lanes):
		offset = min(round(step * index), total - 1)
		found = connection.execute(sql, (int(start_after or 0), offset)).fetchone()
		if found is None:
			break
		row_id = int(found[0])
		# A boundary must move forward, or two lanes would share a slice.
		if row_id > edges[-1]:
			edges.append(row_id)
	if limit:
		# A capped job stops at one row, not at the end of the file, so its last slice
		# must be closed on that row or the lane would import past the cap.
		capped = connection.execute(sql, (int(start_after or 0), total - 1)).fetchone()
		edges.append(int(capped[0]) if capped else None)
	else:
		edges.append(None)
	shards = [_shard(index, edges[index], edges[index + 1]) for index in range(len(edges) - 1)]
	for shard in shards:
		shard["rows"] = _count_range(connection, shard["first_row_id"], shard["end_row_id"])
	return shards


class _Board:
	"""The books of one job's lanes: what is left, what is done, and what to do next.

	Every lane records its own batches here, under one lock, so a reader always sees a
	consistent total instead of a half-applied sum, and the status dictionary is written
	by one thread at a time. Lanes never touch the cache: pause, cancel, and pacing are
	pushed to them by whoever owns the job, which keeps a lane to one database
	connection and no Redis traffic.
	"""

	def __init__(
		self,
		status: dict[str, Any],
		*,
		self_polling: bool = False,
		deadline: float = 0.0,
	):
		self._lock = threading.Lock()
		self._status = status
		# When this worker must hand the job over, so that Frappe's own limit never decides.
		self._deadline = float(deadline or 0)
		# True when the shards run one after another in this very thread, so nobody
		# else is going to read the controls for them.
		self.self_polling = self_polling
		self._pending = [shard for shard in status.get("shards") or [] if not _shard_done(shard)]
		self._active = 0
		self._decision = "run"
		self._rate = 0.0
		self._errors: list[BaseException] = []
		self._published = 0.0

	@property
	def status(self) -> dict[str, Any]:
		return self._status

	def remaining(self) -> int:
		with self._lock:
			return len(self._pending)

	def next_shard(self) -> dict | None:
		with self._lock:
			if self._decision != "run" or not self._pending:
				return None
			return self._pending.pop(0)

	def start_shard(self, shard: dict) -> None:
		with self._lock:
			shard["state"] = "running"
			self._active += 1

	def park_shard(self, shard: dict) -> None:
		"""Put an interrupted slice back at the front, to be resumed where it stopped."""

		with self._lock:
			shard["state"] = "pending"
			self._pending.insert(0, shard)
			self._active = max(0, self._active - 1)

	def finish_shard(self, shard: dict) -> None:
		with self._lock:
			shard["state"] = "done"
			self._active = max(0, self._active - 1)

	def record(
		self,
		shard: dict,
		rows: Sequence[Mapping[str, Any]],
		result: Mapping[str, Any],
	) -> None:
		"""Add one committed batch to the job and to the lane that imported it."""

		with self._lock:
			_apply_result(self._status, rows, result)
			if rows:
				row_id = row_reference(rows[-1])["row_id"]
				if isinstance(row_id, int):
					shard["last_row_id"] = row_id
			for key in ("created", "updated", "failed"):
				shard[key] = int(shard.get(key) or 0) + int(result.get(key) or 0)
			shard["processed"] = int(shard.get("processed") or 0) + len(rows)
			if shard.get("row_ids"):
				shard["cursor"] = int(shard.get("cursor") or 0) + len(rows)

	def record_error(self, exc: BaseException) -> None:
		with self._lock:
			self._errors.append(exc)

	def errors(self) -> list[BaseException]:
		with self._lock:
			return list(self._errors)

	def refresh(self, control: Mapping[str, Any]) -> str:
		"""Take the operator's latest wish — and this worker's own deadline — to the lanes."""

		with self._lock:
			decision = _decision(control)
			if decision == "run" and self.expired():
				# Not a pause and not a failure: the worker is out of time and a fresh one will
				# carry on from these very cursors. The lanes stop at the next batch boundary.
				decision = "handover"
			self._decision = decision
			self._rate = _rate(control)
			return self._decision

	def expired(self) -> bool:
		"""Whether this worker has reached the moment it must hand the job over."""

		return bool(self._deadline) and time.time() >= self._deadline

	def stop(self, decision: str) -> None:
		"""Stop the lanes for a reason of the supervisor's own (budget, repeated failure)."""

		with self._lock:
			self._decision = decision

	def retry_shard(self, shard: dict, exc: BaseException) -> int:
		"""Put a slice that failed back at the front, to resume from its own cursor."""

		with self._lock:
			attempts = int(shard.get("attempts") or 0) + 1
			shard["attempts"] = attempts
			shard["state"] = "pending"
			shard["error"] = _safe_error(exc)
			self._pending.insert(0, shard)
			self._active = max(0, self._active - 1)
			return attempts

	def fail_shard(self, shard: dict, exc: BaseException) -> None:
		"""Record a slice that will not be finished, and keep its error for the job's ending."""

		with self._lock:
			shard["state"] = "failed"
			shard["error"] = _safe_error(exc)
			self._active = max(0, self._active - 1)
			self._errors.append(exc)

	def fatal(self) -> bool:
		"""Whether an error has arrived that no retry can fix (a broken artifact, a refusal)."""

		with self._lock:
			return any(_fatal_shard_error(exc) for exc in self._errors)

	def unfinished(self) -> list[dict[str, Any]]:
		"""The slices this job did not finish, in row order."""

		with self._lock:
			return sorted(
				(shard for shard in self._status.get("shards") or [] if not _shard_done(shard)),
				key=lambda shard: int(shard.get("first_row_id") or 0),
			)

	def decision(self) -> str:
		with self._lock:
			return self._decision

	def rate_share(self) -> float:
		"""Return this lane's share of the requested rows per second, 0 for no ceiling."""

		with self._lock:
			if self._rate <= 0:
				return 0.0
			return self._rate / max(1, self._active)

	def publish(self, job_id: str | None, *, force: bool = False) -> None:
		"""Write the status out, at most once per ``LANE_PUBLISH_SECONDS`` unless forced."""

		now = time.time()
		with self._lock:
			if not force and now - self._published < LANE_PUBLISH_SECONDS:
				return
			self._published = now
			_beat(job_id)
			if job_id:
				_set_status(job_id, self._status)

	def hold(self, seconds: float) -> str:
		"""Sleep, but return early when a pause or a cancel is asked for."""

		until = time.time() + max(0.0, seconds)
		while True:
			decision = self.decision()
			if decision != "run":
				return decision
			left = until - time.time()
			if left <= 0:
				return "run"
			time.sleep(min(left, PACING_SLICE_SECONDS))


def _lane_threads_available() -> bool:
	"""Whether this process can give a lane its own Frappe connection.

	Three things have to hold. Frappe has to be real enough to initialise a site in a
	thread (``init``, ``connect``, ``_dict``) — a source-only harness has none of them.
	And it must not be a test run: the bench test runner keeps everything in one
	connection's transaction, so a lane's second connection waits on locks this process
	already holds and dies of ``LOCK_WAIT_TIMEOUT`` (error 1205) — a property of the
	runner, not of an import. The slices then run one after another in the calling
	thread: slower, never wrong, so the fallback is safe to take silently.
	"""

	if getattr(frappe, "in_test", False):
		return False
	flags = getattr(getattr(frappe, "local", None), "flags", None)
	if isinstance(flags, Mapping) and flags.get("in_test"):
		return False
	return all(callable(getattr(frappe, name, None)) for name in ("init", "connect", "_dict"))


def _lane_hold(board: _Board, rows: int, started: float) -> str:
	"""Hold one lane to its share of the requested pace, and report a stop."""

	while True:
		decision = board.decision()
		if decision != "run":
			return decision
		rate = board.rate_share()
		if rate <= 0:
			return "run"
		ahead = rows / rate - (time.time() - started)
		if ahead <= 0:
			return "run"
		decision = board.hold(min(ahead, PACING_SLICE_SECONDS))
		if decision != "run":
			return decision


def _run_shard(
	board: _Board,
	connection: sqlite3.Connection,
	shard: dict,
	provider,
	importer,
	batch_size: int,
	dry_run: bool,
	job_id: str | None,
) -> bool:
	"""Import one slice. Returns True when a pause or cancel interrupted it."""

	row_ids = shard.get("row_ids") or None
	if row_ids:
		# A retry slice resumes after the ids it already consumed.
		row_ids = row_ids[int(shard.get("cursor") or 0) :]
	pending: list[Mapping[str, Any]] = []
	rows_done = 0
	started = time.time()
	for row in _stream_rows(
		connection,
		int(shard.get("last_row_id") or 0),
		batch_size,
		0,
		row_ids,
		shard.get("end_row_id"),
	):
		pending.append(row)
		if len(pending) < batch_size:
			continue
		board.record(shard, pending, _import_rows(provider, importer, pending, dry_run, job_id))
		rows_done += len(pending)
		pending = []
		if board.self_polling:
			board.refresh(_control(job_id))
		board.publish(job_id)
		if board.expired():
			# Out of time, but not out of work: park the slice at this committed row and let a
			# fresh worker carry on from it.
			return True
		if _lane_hold(board, rows_done, started) != "run":
			return True
	if pending:
		board.record(shard, pending, _import_rows(provider, importer, pending, dry_run, job_id))
		board.publish(job_id, force=True)
		if _lane_hold(board, rows_done + len(pending), started) != "run":
			return True
	return False


def _lane_body(
	board: _Board,
	*,
	source_path: str,
	import_type: str,
	batch_size: int,
	dry_run: bool,
	job_id: str | None,
) -> None:
	"""Import the slices this lane is handed, until there are none or a stop is asked."""

	provider = _provider()
	importer = frappe._dict(import_type=import_type)
	connection = None
	# One cache for this lane: the artifact repeats the same few thousand values across
	# millions of rows, and every repeat would otherwise be two more queries.
	with import_cache.activated() as cache:
		try:
			while True:
				if board.self_polling:
					board.refresh(_control(job_id))
				shard = board.next_shard()
				if shard is None:
					return
				if connection is None:
					connection = _connect(source_path)
				board.start_shard(shard)
				try:
					interrupted = _run_shard(
						board, connection, shard, provider, importer, batch_size, dry_run, job_id
					)
				except Exception as exc:
					if _fatal_shard_error(exc) or int(shard.get("attempts") or 0) + 1 >= LANE_ATTEMPTS:
						# Nothing a retry can fix, or this is the last attempt: the slice is
						# recorded as unfinished rather than left looking busy forever — the
						# defect behind a real job that showed "3 running" for hours.
						board.fail_shard(shard, exc)
						return
					attempts = board.retry_shard(shard, exc)
					board.publish(job_id, force=True)
					frappe.logger("datavault.db_import").warning(
						f"Datavault import job {job_id or 'inline'}: slice "
						f"{int(shard.get('index') or 0) + 1} restarted from row "
						f"{int(shard.get('last_row_id') or 0)} (attempt {attempts} of "
						f"{LANE_ATTEMPTS}) after {type(exc).__name__}"
					)
					# A lane that just lost its connection cannot trust the one it has.
					with contextlib.suppress(Exception):
						connection.close()
					connection = None
					continue
				if interrupted:
					board.park_shard(shard)
					return
				board.finish_shard(shard)
				board.publish(job_id, force=True)
		finally:
			if connection is not None:
				with contextlib.suppress(Exception):
					connection.close()
			_report_lookups(job_id, cache)


def _report_lookups(job_id: str | None, cache) -> None:
	"""Say what the lane's cache saved, in the log rather than in the page.

	The page shows rows and time; the measure of the cache is a different thing — how many of the
	per-row lookups never reached the database — and it belongs where an operator debugging a slow
	import will look for it.
	"""

	stats = cache.stats()
	if stats["hits"] or stats["misses"]:
		frappe.logger("datavault.db_import").info(
			f"Datavault import job {job_id or 'inline'}: lookups answered from memory "
			f"{stats['hits']}, asked of the database {stats['misses']}"
		)


def _lane_entry(board: _Board, options: Mapping[str, Any]) -> Callable[[], None]:
	"""Return one lane thread's target, with the parent's site and user captured.

	A thread starts with an empty ``frappe.local``, so it re-initialises the site and
	opens its own database connection; that connection is its own transaction, which is
	what makes the lanes independent. The user is carried over so the rows are owned by
	whoever started the import.
	"""

	local = getattr(frappe, "local", None)
	site = getattr(local, "site", None)
	sites_path = getattr(local, "sites_path", None) or "."
	user = getattr(getattr(local, "session", None), "user", None) or getattr(
		getattr(frappe, "session", None), "user", "Administrator"
	)

	def target() -> None:
		try:
			frappe.init(site=site, sites_path=sites_path)
			frappe.connect()
			frappe.local.session = frappe._dict(user=user, data=frappe._dict(user=user), sid=None)
			frappe.local.user = user
			_lane_body(board, **options)
		except BaseException as exc:
			board.record_error(exc)
		finally:
			with contextlib.suppress(Exception):
				frappe.destroy()

	return target


def _run_lanes(
	*,
	source_path: str,
	import_type: str,
	batch_size: int,
	dry_run: bool,
	job_id: str | None,
	status: dict[str, Any],
) -> dict[str, Any]:
	"""Run a job's slices on as many lanes as this server can carry.

	The supervisor loop owns the controls: it reads pause, cancel, and pacing from the
	cache, hands them to the board, and publishes the counter snapshot the page reads.
	Lanes only import, so a slow lane can never make the job look stale.
	"""

	threaded = _lane_threads_available()
	options = {
		"source_path": source_path,
		"import_type": import_type,
		"batch_size": batch_size,
		"dry_run": dry_run,
		"job_id": job_id,
	}
	board = _Board(
		status,
		self_polling=not threaded,
		deadline=float(status.get("deadline_at") or 0),
	)
	if not board.remaining():
		return _finish_job(job_id, status)
	if not threaded:
		# One connection, one slice at a time, in this thread.
		try:
			_lane_body(board, **options)
		except Exception as exc:
			board.record_error(exc)
		return _after_lanes(board, job_id, status)

	lanes = max(1, min(int(status.get("worker_lanes") or 1), board.remaining()))
	counter = itertools.count(1)
	target = _lane_entry(board, options)

	def start_lane() -> threading.Thread:
		thread = threading.Thread(target=target, name=f"datavault-import-{next(counter)}", daemon=True)
		thread.start()
		return thread

	threads = [start_lane() for _ in range(lanes)]
	# Every slice gives up after LANE_ATTEMPTS, so this many replacements is already generous;
	# it exists so a lane that dies at once cannot spawn forever.
	replacements = max(1, len(status.get("shards") or [])) * LANE_ATTEMPTS
	try:
		while True:
			board.refresh(_control(job_id))
			board.publish(job_id)
			if board.decision() != "run":
				# A pause, a cancel, a hand-over, or a failure the supervisor itself decided.
				break
			if any(thread.is_alive() for thread in threads):
				time.sleep(LANE_TICK_SECONDS)
				continue
			# Every lane has stopped. Work left means a lane died — or lost its connection — and
			# a fresh one, with its own site and connection, takes the slice over from its cursor.
			if not board.remaining():
				break
			if board.fatal():
				board.stop("fail")
				break
			if replacements <= 0:
				board.stop("fail")
				break
			replacements -= 1
			frappe.logger("datavault.db_import").warning(
				f"Datavault import job {job_id or 'inline'}: {board.remaining()} slice(s) left with "
				f"no live lane; starting replacements"
			)
			threads = [start_lane() for _ in range(min(lanes, board.remaining()))]
	finally:
		for thread in threads:
			thread.join()
	return _after_lanes(board, job_id, status)


def _after_lanes(board: _Board, job_id: str | None, status: dict[str, Any]) -> dict[str, Any]:
	"""Say how a run ended: finished, handed over, stopped, or failed with its rows named.

	The rule this replaces recorded lane errors and then let the job look like it was still
	running, which is how a real import sat at 74% with two lanes frozen and no way to tell.
	"""

	board.publish(job_id, force=True)
	decision = board.decision()
	if decision == "handover":
		return _hand_over(job_id, status)
	if decision in ("pause", "cancel"):
		# An operator's wish is not a failure: the slices keep their cursors for the resume.
		return _stop_job(job_id, status, decision)
	unfinished = board.unfinished()
	if unfinished:
		raise ImportIncomplete(_incomplete_message(unfinished, len(status.get("shards") or [])))
	if board.errors():
		# Slices that failed and were completed by a replacement lane cost time, not rows.
		frappe.logger("datavault.db_import").info(
			f"Datavault import job {job_id or 'inline'}: {len(board.errors())} lane failure(s) "
			"recovered by a replacement lane"
		)
	return _finish_job(job_id, status)


def _hand_over(job_id: str | None, status: dict[str, Any]) -> dict[str, Any]:
	"""Stop at a committed row and queue a fresh worker to carry on with the same job id.

	Frappe kills a worker that reaches its enqueue timeout, and a real 1.2-million-row import
	died that way at 74% after ten hours. A job therefore stops five minutes before its budget,
	keeps every lane's cursor in the status, and enqueues itself again: the limit costs the
	seconds it takes to start the next worker, not the work.
	"""

	_stop_clock(status)
	now = int(time.time())
	status["state"] = "paused"
	status["paused_at"] = now
	status["handover_at"] = now
	status["handovers"] = int(status.get("handovers") or 0) + 1
	_set_control(job_id, pause=False)
	_set_status(job_id, status)
	if job_id:
		_enqueue(
			job_id,
			_source_path(status.get("source_path")),
			_provider_import_type(status.get("import_type")),
			_batch_size(status.get("batch_size")),
			int(status.get("last_row_id") or 0),
			_remaining_limit(status),
			is_true(status.get("dry_run")),
			0 if status.get("auto_lanes", True) else int(status.get("worker_lanes") or 0),
			rows=int(status.get("total") or 0),
		)
	frappe.logger("datavault.db_import").info(
		f"Datavault import job {job_id or 'inline'} handed over to a fresh worker at row "
		f"{int(status.get('last_row_id') or 0)} after {status['handovers']} hand-over(s)"
	)
	return _status_snapshot(job_id, status)


def _resolve_lanes(status: dict[str, Any], requested: int = 0) -> int:
	"""Return how many lanes this session may run, recording the plan in the status."""

	wanted = int(requested or 0)
	if wanted > 0:
		lanes = max(1, min(wanted, import_capacity.MAX_LANES))
		status["auto_lanes"] = False
		status["worker_lanes"] = lanes
		return lanes
	if not status.get("auto_lanes", True):
		stored = int(status.get("worker_lanes") or 0)
		if stored:
			return max(1, min(stored, import_capacity.MAX_LANES))
	capacity = import_capacity.detect()
	planned = import_capacity.plan(capacity)
	status["capacity"] = {**capacity, "plan": planned}
	status["auto_lanes"] = True
	lanes = int(planned["lanes"])
	if not _lane_threads_available():
		# Slices without threads are imported one after another, which is slower and
		# harder to resume. One lane is the honest answer where lanes cannot run.
		lanes = 1
	status["worker_lanes"] = lanes
	return lanes


def _pace_and_check(job_id: str | None, status: dict[str, Any], taken: int) -> str:
	"""Hold the requested rows per second, and report a pause or cancel while waiting.

	Sleeps in short slices, so a control request is noticed within a fraction of a
	second even at a very low rate.
	"""

	while True:
		control = _control(job_id)
		decision = _decision(control)
		if decision != "run":
			return decision
		rate = _rate(control)
		if rate <= 0:
			return "run"
		ahead = taken / rate - _elapsed(status)
		if ahead <= 0:
			return "run"
		time.sleep(min(PACING_SLICE_SECONDS, ahead))
		_beat(job_id)


def _checkpoint(
	provider,
	importer,
	pending: list[Mapping[str, Any]],
	status: dict[str, Any],
	dry_run: bool,
	job_id: str | None,
	*,
	must_flush: bool,
) -> tuple[list[Mapping[str, Any]], str]:
	"""Commit what is pending when asked to, then hold the requested pace.

	Returns the rows still pending and the control decision. A pause or cancel commits
	the rows in flight first, so nothing is lost and nothing is half-written. While a
	pace is set, every checkpoint becomes a commit, which keeps transactions short and
	the observed rate smooth instead of one burst per batch.
	"""

	control = _control(job_id)
	decision = _decision(control)
	if pending and (must_flush or decision != "run" or _rate(control) > 0):
		_run_batch(provider, importer, pending, status, dry_run, job_id)
		pending = []
		if decision != "run":
			return pending, decision
		return pending, _pace_and_check(job_id, status, status["processed"])
	_beat(job_id)
	return pending, decision


def _stop_job(job_id: str, status: dict[str, Any], decision: str) -> dict[str, Any]:
	"""Record a pause or cancel, keeping the position a resume continues from."""

	_stop_clock(status)
	now = int(time.time())
	if decision == "cancel":
		status["state"] = "cancelled"
		status["cancelled_at"] = now
		_set_control(job_id, pause=False, cancel=False)
	else:
		status["state"] = "paused"
		status["paused_at"] = now
		_set_control(job_id, pause=False)
	_set_status(job_id, status)
	return _status_snapshot(job_id, status)


def _finish_job(job_id: str | None, status: dict[str, Any]) -> dict[str, Any]:
	_stop_clock(status)
	status["state"] = "completed" if not status["failed"] else "completed_with_errors"
	status["finished_at"] = int(time.time())
	if job_id:
		_set_status(job_id, status)
	return _status_snapshot(job_id, status)


def _mark_failed(job_id: str | None, status: dict[str, Any], exc: BaseException) -> None:
	_stop_clock(status)
	status["state"] = "failed"
	status["error"] = _safe_error(exc)
	status["finished_at"] = int(time.time())
	if job_id:
		_set_status(job_id, status)


def _job_row_ids(status: Mapping[str, Any]) -> list[int] | None:
	"""Return the row filter a retry job carries, if any."""

	row_ids = status.get("row_ids") or []
	try:
		values = [int(row_id) for row_id in row_ids][:MAX_RETRY_ROWS]
	except (TypeError, ValueError):
		return None
	return values or None


def _import_artifact(
	source_path: str,
	import_type: str,
	batch_size: int,
	start_after: int,
	limit: int,
	dry_run: bool,
	job_id: str | None,
	status: dict[str, Any] | None = None,
	worker_lanes: int = DEFAULT_WORKER_LANES,
) -> dict[str, Any]:
	"""Import the artifact, publishing progress and honouring pause, cancel, and pacing.

	With more than one lane the rows are cut into slices, and each slice is imported on
	its own thread with its own database connection; the totals, the failures, and the
	progress are shared. ``worker_lanes`` of 0 asks ``import_capacity`` how many this
	server can carry, which is also what a resumed job remembers.
	"""

	provider = _provider()
	importer = frappe._dict(import_type=import_type)
	status = (
		status
		if isinstance(status, dict)
		else _new_status(job_id, source_path, import_type, dry_run, start_after)
	)
	if job_id and status.get("state") in FINISHED_STATES:
		# A job the user cancelled (or one that already finished) must not run again
		# when a worker that was queued before the request finally arrives.
		return _status_snapshot(job_id, status)
	status["batch_size"] = batch_size
	# ``row_limit`` belongs to the job, not to this session: resuming passes what is
	# left of it, so writing that back would shrink the cap on every resume.
	row_ids = _job_row_ids(status)
	lanes = _resolve_lanes(status, worker_lanes)
	_start_clock(status, start_after)
	_beat(job_id)
	if job_id:
		_set_status(job_id, status)
	try:
		with contextlib.closing(_connect(source_path)) as connection:
			_require_columns(connection)
			_require_format(connection)
			if not status.get("total"):
				status["total"] = _count_rows(connection, status["start_row_id"], limit, row_ids)
			# This worker's own limit, five minutes short of the one Frappe enforces: reaching
			# it hands the job over instead of losing it.
			_set_deadline(status)
			decision = _control_decision(job_id)
			if decision != "run":
				return _stop_job(job_id, status, decision)
			if not status.get("shards") and lanes > 1:
				# The slices are planned once and kept with the job: a resume continues
				# each lane from its own cursor instead of guessing where to restart.
				status["shards"] = _plan_shards(connection, status["start_row_id"], limit, row_ids, lanes)
				_set_status(job_id, status)
			if status.get("shards"):
				return _run_lanes(
					source_path=source_path,
					import_type=import_type,
					batch_size=batch_size,
					dry_run=dry_run,
					job_id=job_id,
					status=status,
				)
			pending: list[Mapping[str, Any]] = []
			for row in _stream_rows(connection, start_after, batch_size, limit, row_ids):
				pending.append(row)
				if len(pending) >= batch_size:
					pending, decision = _checkpoint(
						provider, importer, pending, status, dry_run, job_id, must_flush=True
					)
				elif len(pending) % CHECKPOINT_ROWS == 0:
					pending, decision = _checkpoint(
						provider, importer, pending, status, dry_run, job_id, must_flush=False
					)
				else:
					continue
				if decision != "run":
					return _stop_job(job_id, status, decision)
				if _deadline_passed(status):
					return _hand_over(job_id, status)
			if pending:
				_run_batch(provider, importer, pending, status, dry_run, job_id)
			# A paced run keeps its promise after the last rows too, and a pause or
			# cancel that arrives during that wait is still honoured.
			decision = _pace_and_check(job_id, status, status["processed"])
			if decision != "run":
				return _stop_job(job_id, status, decision)
	except sqlite3.DatabaseError as exc:
		error = _artifact_error(exc)
		_mark_failed(job_id, status, error)
		raise error from None
	except Exception as exc:
		_mark_failed(job_id, status, exc)
		raise
	return _finish_job(job_id, status)


def _normalize(
	source_path: Any, import_type: Any, batch_size: Any, start_after: Any, limit: Any
) -> tuple[str, str, int, int, int]:
	_require_import_permission()
	return (
		_source_path(source_path),
		_provider_import_type(import_type),
		_batch_size(batch_size),
		_whole_number(start_after, label=_("Start row id")),
		_row_limit(limit),
	)


def _enqueue(
	job_id: str,
	source_path: str,
	import_type: str,
	batch_size: int,
	start_after: int,
	limit: int,
	dry_run: bool,
	worker_lanes: int = 0,
	rows: int = 0,
) -> None:
	frappe.enqueue(
		"datavault.db_import.run_background",
		source_path=source_path,
		import_type=import_type,
		batch_size=batch_size,
		start_after=start_after,
		row_limit=limit,
		dry_run=dry_run,
		worker_lanes=worker_lanes,
		# Not ``job_id``: enqueue keeps that name for itself and would drop it.
		import_job_id=job_id,
		user=frappe.session.user,
		queue="long",
		# The worker's own limit must outlast the work: a folder of 500 artifacts held a job for
		# ten hours, and a fixed twelve would have killed the next one.
		timeout=job_timeout_seconds(rows),
	)


def _new_job(
	source_path: str,
	import_type: str,
	dry_run: bool,
	start_after: int,
	batch_size: int,
	limit: int,
	retry_of: str | None = None,
	worker_lanes: int = 0,
) -> tuple[str, dict[str, Any]]:
	"""Create, publish, and remember a new job, so progress is watchable either way."""

	job_id = frappe.generate_hash(length=16)
	status = _new_status(job_id, source_path, import_type, dry_run, start_after, state="queued")
	status["batch_size"] = batch_size
	status["row_limit"] = limit
	status["retry_of"] = retry_of
	# 0 means "decide when the job starts", so the answer is measured then, on the
	# machine that will actually run it.
	status["worker_lanes"] = max(0, min(int(worker_lanes or 0), import_capacity.MAX_LANES))
	status["auto_lanes"] = not status["worker_lanes"]
	_set_status(job_id, status)
	_remember_job(job_id)
	return job_id, status


def _remaining_limit(status: Mapping[str, Any]) -> int:
	"""Return the row cap left for a resumed session, where 0 means no cap."""

	limit = int(status.get("row_limit") or 0)
	if not limit:
		return 0
	return max(0, limit - int(status.get("processed") or 0))


def import_database(
	source_path: str,
	import_type: str = "insert",
	batch_size: int = DEFAULT_BATCH_SIZE,
	start_after: int = 0,
	limit: int = 0,
	dry_run: bool = False,
	background: bool = False,
	rows_per_second: float = 0,
	worker_lanes: int = DEFAULT_WORKER_LANES,
) -> dict[str, Any]:
	"""Import every row of a ``datavault organize`` artifact.

	Run it from the bench command line::

	    bench --site <site> execute datavault.db_import.import_database \\
	        --kwargs "{'source_path': '/path/artifact.sqlite', 'import_type': 'insert'}"

	``import_type`` is ``insert``, ``update``, or ``upsert``. ``dry_run`` reports what
	every row would do without inserting, updating, or committing anything. ``limit``
	caps the number of rows, and ``start_after`` resumes a partial run; both rows and
	commits are ordered by ``row_id``, so a resume never repeats finished work.

	Every run gets a job id, even inline, so its progress can be read with
	``get_database_import_status`` while it works or after it ends. ``rows_per_second``
	sets a pace at the start; ``set_database_import_pacing`` changes it while running.

	``worker_lanes`` is how many slices to import at once. Leave it at 0 and
	``import_capacity`` measures the server — cores, memory, and free database
	connections — and says how many lanes fit, with its reasons. A number is honoured
	up to ``import_capacity.MAX_LANES``, even past what this server suggests.
	"""

	path, label, size, resume_from, row_limit = _normalize(
		source_path, import_type, batch_size, start_after, limit
	)
	rate = _validated_rate(rows_per_second)
	dry_run_flag = is_true(dry_run)
	lanes = _validated_lanes(worker_lanes)
	job_id, status = _new_job(path, label, dry_run_flag, resume_from, size, row_limit, worker_lanes=lanes)
	if rate:
		_set_control(job_id, rows_per_second=rate)
	if is_true(background):
		_enqueue(job_id, path, label, size, resume_from, row_limit, dry_run_flag, lanes)
		return _status_snapshot(job_id, status)
	return _import_artifact(path, label, size, resume_from, row_limit, dry_run_flag, job_id, status, lanes)


def run_background(
	source_path: str,
	import_type: str = "insert",
	batch_size: int = DEFAULT_BATCH_SIZE,
	start_after: int = 0,
	row_limit: int = 0,
	dry_run: bool = False,
	import_job_id: str | None = None,
	user: str | None = None,
	worker_lanes: int = DEFAULT_WORKER_LANES,
) -> dict[str, Any]:
	"""Run or resume one queued database import, as the user who queued it."""

	if user and frappe.session.user != user:
		frappe.throw(_("This import job belongs to another user"), frappe.PermissionError)
	try:
		path, label, size, resume_from, limit = _normalize(
			source_path, import_type, batch_size, start_after, row_limit
		)
		return _import_artifact(
			path,
			label,
			size,
			resume_from,
			limit,
			is_true(dry_run),
			import_job_id,
			_stored_status(import_job_id),
			_validated_lanes(worker_lanes),
		)
	except Exception as exc:
		status = _stored_status(import_job_id) if import_job_id else None
		if status is None and import_job_id:
			# The job stopped before it could publish anything; publish the failure.
			status = _new_status(
				import_job_id, str(source_path or ""), str(import_type or ""), is_true(dry_run), 0
			)
		if status is not None and status.get("state") != "failed":
			_mark_failed(import_job_id, status, exc)
		frappe.logger("datavault.db_import").warning(
			f"Datavault database import job {import_job_id or 'inline'} failed: {type(exc).__name__}"
		)
		if isinstance(exc, frappe.PermissionError):
			raise
		# A job's traceback reaches the Error Log, so its message must be value-free.
		raise frappe.ValidationError(_("The database import stopped: {0}").format(_safe_error(exc))) from None


@frappe.whitelist(methods=["POST"])
def pause_database_import(job_id: str) -> dict[str, Any]:
	"""Ask a running import to stop after the rows it is importing right now.

	The rows in flight are committed and the job keeps its place, so ``resume``
	continues exactly there. Pausing a job that has not started yet parks it at once.
	"""

	_require_import_permission()
	job_id = _job_name(job_id)
	status = _require_status(job_id)
	state = status.get("state")
	if state in STOPPED_STATES:
		return _status_snapshot(job_id, status)
	_set_control(job_id, pause=True)
	if state == "queued":
		# No worker has started, so there is nothing to wait for.
		_stop_clock(status)
		status["state"] = "paused"
		status["paused_at"] = int(time.time())
		_set_status(job_id, status)
	return _status_snapshot(job_id, status)


@frappe.whitelist(methods=["POST"])
def resume_database_import(job_id: str, background: bool = True) -> dict[str, Any]:
	"""Continue a paused or failed import from the last row it committed."""

	_require_import_permission()
	job_id = _job_name(job_id)
	status = _require_status(job_id)
	state = status.get("state")
	adopted = state in ACTIVE_STATES and _abandoned(job_id, status)
	if state in ACTIVE_STATES and not adopted:
		frappe.throw(_("This import is still running"), frappe.ValidationError)
	if adopted:
		# The worker is gone; the slices kept their cursors, so this resume takes them over.
		frappe.logger("datavault.db_import").info(
			f"Datavault import job {job_id}: the worker stopped reporting; resuming from row "
			f"{int(status.get('last_row_id') or 0)}"
		)
	if state == "cancelled":
		frappe.throw(_("A cancelled import cannot be resumed"), frappe.ValidationError)
	if state in ("completed", "completed_with_errors"):
		frappe.throw(_("This import has already finished"), frappe.ValidationError)
	limit = _remaining_limit(status)
	if status.get("row_limit") and not limit:
		frappe.throw(_("This import reached its row limit"), frappe.ValidationError)
	_set_control(job_id, pause=False, cancel=False)
	status["state"] = "queued"
	status["resumed_at"] = int(time.time())
	status["error"] = None
	_set_status(job_id, status)
	path = _source_path(status.get("source_path"))
	label = _provider_import_type(status.get("import_type"))
	size = _batch_size(status.get("batch_size"))
	dry_run = is_true(status.get("dry_run"))
	start_after = int(status.get("last_row_id") or 0)
	if is_true(background):
		# An automatic job measures the server again on resume; a job the operator
		# sized keeps the number it was given.
		lanes = 0 if status.get("auto_lanes", True) else int(status.get("worker_lanes") or 0)
		_enqueue(job_id, path, label, size, start_after, limit, dry_run, lanes)
		return _status_snapshot(job_id, status)
	return _import_artifact(path, label, size, start_after, limit, dry_run, job_id, status)


@frappe.whitelist(methods=["POST"])
def cancel_database_import(job_id: str) -> dict[str, Any]:
	"""Stop an import for good; a cancelled import cannot be resumed."""

	_require_import_permission()
	job_id = _job_name(job_id)
	status = _require_status(job_id)
	state = status.get("state")
	if state in FINISHED_STATES:
		return _status_snapshot(job_id, status)
	if state == "running" and not _abandoned(job_id, status):
		# The worker commits the rows in flight, then reports cancelled.
		_set_control(job_id, cancel=True, pause=False)
		return _status_snapshot(job_id, status)
	# A job whose worker is gone cannot report back, so it is cancelled here and now.
	_stop_clock(status)
	status["state"] = "cancelled"
	status["cancelled_at"] = int(time.time())
	_set_control(job_id, pause=False)
	_set_status(job_id, status)
	return _status_snapshot(job_id, status)


@frappe.whitelist(methods=["POST"])
def set_database_import_pacing(job_id: str, rows_per_second: float = 0) -> dict[str, Any]:
	"""Set or clear a running import's rows-per-second ceiling; 0 means no ceiling."""

	_require_import_permission()
	job_id = _job_name(job_id)
	status = _require_status(job_id)
	if status.get("state") in FINISHED_STATES:
		frappe.throw(_("This import has already finished"), frappe.ValidationError)
	_set_control(job_id, rows_per_second=_validated_rate(rows_per_second))
	return _status_snapshot(job_id, status)


@frappe.whitelist(methods=["POST"])
def set_database_import_lanes(job_id: str, worker_lanes: int = 0) -> dict[str, Any]:
	"""Choose how many lanes a job runs, where 0 asks the server how many it can carry.

	A running import cannot grow threads it was not started with, so this is refused
	while it runs: pause it, set the lanes, resume. The slices themselves are kept, so
	a resume with more lanes simply hands more of them out at once.
	"""

	_require_import_permission()
	job_id = _job_name(job_id)
	status = _require_status(job_id)
	state = status.get("state")
	if state == "running":
		frappe.throw(_("Pause this import before changing its worker lanes"), frappe.ValidationError)
	if state in FINISHED_STATES:
		frappe.throw(_("This import has already finished"), frappe.ValidationError)
	lanes = _validated_lanes(worker_lanes)
	if lanes:
		# More lanes than slices would leave threads with nothing to do, so the plan is
		# cut to the work that is left.
		remaining = len([shard for shard in status.get("shards") or [] if not _shard_done(shard)])
		if status.get("shards") and remaining:
			lanes = min(lanes, remaining)
	elif status.get("shards"):
		# Going back to "decide for me" re-measures on the next resume, but the slices
		# already planned stay as they are: their cursors are what a resume reads.
		lanes = 0
	status["worker_lanes"] = lanes
	status["auto_lanes"] = not lanes
	if not lanes:
		status["capacity"] = {}
	_set_status(job_id, status)
	return _status_snapshot(job_id, status)


@frappe.whitelist()
def get_database_import_capacity(worker_lanes: int = 0) -> dict[str, Any]:
	"""Measure this server and say how many import lanes it can carry, and why.

	Reads the cores and memory the process may use, the database's connection limit
	and how many are free, and returns every ceiling considered. Nothing is written and
	no value is read from the artifact, so it is safe to call from the page while an
	import runs.
	"""

	_require_import_permission()
	return import_capacity.describe(requested=_validated_lanes(worker_lanes))


@frappe.whitelist(methods=["POST"])
def retry_failed_database_import(job_id: str, background: bool = True) -> dict[str, Any]:
	"""Import again only the rows this job reported as failed.

	The retry is a new job with its own progress, linked to the original by
	``retry_of``. At most ``MAX_RETRY_ROWS`` rows are remembered, which is why a very
	large failure set has to be fixed in the data and re-imported.
	"""

	_require_import_permission()
	job_id = _job_name(job_id)
	source = _require_status(job_id)
	if source.get("state") in ACTIVE_STATES:
		frappe.throw(
			_("Wait for this import to stop before retrying its failed rows"), frappe.ValidationError
		)
	failed_rows = _job_row_ids({"row_ids": source.get("failed_row_ids") or []}) or []
	if not failed_rows:
		frappe.throw(_("This import has no failed rows to retry"), frappe.ValidationError)
	path = _source_path(source.get("source_path"))
	label = _provider_import_type(source.get("import_type"))
	dry_run = is_true(source.get("dry_run"))
	size = _batch_size(source.get("batch_size"))
	retry_id, status = _new_job(path, label, dry_run, 0, size, 0, retry_of=source.get("job_id") or job_id)
	status["row_ids"] = failed_rows
	_set_status(retry_id, status)
	if is_true(background):
		_enqueue(retry_id, path, label, size, 0, 0, dry_run)
		return _status_snapshot(retry_id, status)
	return _import_artifact(path, label, size, 0, 0, dry_run, retry_id, status)


@frappe.whitelist()
def list_database_import_jobs() -> list[dict[str, Any]]:
	"""Return the current user's recent database imports, newest first."""

	_require_import_permission()
	jobs = []
	for job_id in frappe.cache().get_value(_jobs_key()) or []:
		status = _stored_status(job_id)
		if status:
			jobs.append(_status_snapshot(job_id, status))
	return jobs


@frappe.whitelist()
def get_database_import_status(job_id: str) -> dict[str, Any]:
	"""Return the counters, clock, and controls of one of the current user's imports."""

	_require_import_permission()
	job_id = _job_name(job_id)
	return _status_snapshot(job_id, _require_status(job_id))


@frappe.whitelist(methods=["POST"])
def import_database_api(
	source_path: str,
	import_type: str = "insert",
	batch_size: int = DEFAULT_BATCH_SIZE,
	start_after: int = 0,
	limit: int = 0,
	dry_run: bool = False,
	background: bool = True,
	rows_per_second: float = 0,
	worker_lanes: int = DEFAULT_WORKER_LANES,
) -> dict[str, Any]:
	"""Start a whole-database import from an artifact already on the server.

	The path is resolved on the server, so this API is for an operator who has put the
	file there; it still requires the same permission as the Desk import.
	``worker_lanes`` of 0 measures the server and decides (see
	``get_database_import_capacity``).
	"""

	return import_database(
		source_path=source_path,
		import_type=import_type,
		batch_size=batch_size,
		start_after=start_after,
		limit=limit,
		dry_run=dry_run,
		background=background,
		rows_per_second=rows_per_second,
		worker_lanes=worker_lanes,
	)


@frappe.whitelist()
def inspect_database_api(
	source_path: str, import_type: str = "insert", limit: int = DEFAULT_PREVIEW_ROWS
) -> dict[str, Any]:
	"""Describe the artifact before a run, and preview its first rows.

	The answer holds the row count, the columns, the organizer's own summary and skip
	breakdown, and the provider's preview warnings.  Nothing in it is a stored value.
	"""

	_require_import_permission()
	path = _source_path(source_path)
	summary = artifact_summary(path)
	label = _provider_import_type(import_type)
	preview_limit = min(_row_limit(limit) or DEFAULT_PREVIEW_ROWS, MAX_BATCH_SIZE)
	rows = list(iter_artifact_rows(path, limit=preview_limit))
	summary["preview"] = _validate_rows(_provider(), rows, label)
	return summary
