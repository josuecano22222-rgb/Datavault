"""The ledger of database artifacts: what was found, what was imported, and what has gone.

Discovery without a ledger would offer the same file forever, which is the problem this module
solves. Every artifact ever seen in the import folder has one row in **Datavault Import Artifact**,
and the row's state decides what the Desk shows:

    Discovered ──import──▶ Importing ──finish──▶ Imported
        ▲                      │                    │
        │                      └──fail──▶ Failed    │ file changed
        │                                           ▼
        └────────── file returns ────── Missing ◀── file deleted / Changed

Two rules make the list trustworthy:

- **A file that was imported is not offered again**, even if it was moved or renamed: rows are keyed
  by path, but an imported file whose *fingerprint* matches a new row makes that row an Imported
  duplicate, so a copy in another folder is not imported twice.
- **A deleted file is remembered, not forgotten.** The row becomes `Missing` and leaves the ready
  list; when the file reappears with the same fingerprint the row returns to what it was, so an
  import that happened once stays done.

Nothing here imports a database: `datavault.api.import_queue` does that, and this module is what it
records the outcome in.
"""

from __future__ import annotations

import hashlib
import os
from datetime import datetime
from pathlib import Path
from typing import Any

import frappe
from frappe.utils import cint, get_datetime, now_datetime

from datavault.artifact_scan import (
	DATAVAULT,
	describe,
	is_importable,
	quick_fingerprint,
	resolve_root,
	scan,
)
from datavault.database import short_lock_wait
from datavault.translation import _

DOCTYPE = "Datavault Import Artifact"

#: Site configuration key that names the folder. Absolute, because a relative path in a bench would
#: mean whatever the worker's working directory happened to be.
FOLDER_CONFIG_KEY = "datavault_import_artifacts_path"
DEFAULT_FOLDER = "/home/frappe/artifacts"

DISCOVERED = "Discovered"
#: A row a queued job has taken responsibility for but has not started yet. The distinction is the
#: whole point: a folder job of five hundred files used to mark every one of them `Importing` at the
#: click, so the page showed five hundred imports that were not running — and a worker that died
#: stranded all five hundred at once instead of one.
QUEUED = "Queued"
IMPORTING = "Importing"
IMPORTED = "Imported"
CHANGED = "Changed"
MISSING = "Missing"
FAILED = "Failed"
UNSUPPORTED = "Unsupported"

#: States the list offers for import. `Changed` and `Failed` are here on purpose: a re-import is a
#: normal response to both, and hiding them would make a failed file disappear without a trace.
READY_STATES = (DISCOVERED, CHANGED, FAILED)
#: States that mean a queued job already owns the row: importing it now (Importing) or waiting its
#: turn (Queued). Both leave the ready list, and both are released by the sweep if the worker dies.
RESERVED_STATES = (QUEUED, IMPORTING)
#: States that mean "this file is done" — the answer to "do not show it again".
SETTLED_STATES = (IMPORTED,)

#: One page load reconciles the folder with the ledger. The scan is given this long, so a request
#: cannot sit on a mounted or enormous folder until the proxy gives up with a 504; whatever was not
#: reached is left for the next scan and reported as truncated. Override with
#: `datavault_import_scan_seconds` (0 disables the limit and scans everything).
SCAN_SECONDS_CONFIG_KEY = "datavault_import_scan_seconds"
DEFAULT_SCAN_SECONDS = 20.0

#: `COUNT(*)` is answered by walking the artifact's b-tree, so it costs what the file's pages cost:
#: a couple of hundred milliseconds on a 4-million-row artifact, minutes on a twenty-gigabyte one.
#: A file above this size is not counted — its row count stays unknown until the import reports the
#: rows it actually processed — because the number is informational and the page load is not.
ROW_COUNT_MB_CONFIG_KEY = "datavault_import_count_rows_max_mb"
DEFAULT_ROW_COUNT_MAX_MB = 128.0

#: How many ledger rows are read in one query. A scan of a full folder used to ask the database once
#: per file; the same rows now arrive in one statement, with a per-key lookup only past this cap.
LEDGER_BATCH_LIMIT = 10000

#: How stale `last_seen` may get before a scan refreshes it. Every page load scans the folder; writing
#: every row on every scan would be 2,000 updates for a glance at the page, and would move `modified`
#: on rows nobody changed — which is also what the stale-claim check reads.
LAST_SEEN_REFRESH_HOURS = 1

#: How many rows one page load may refresh for `last_seen` alone. Without a cap, the first page
#: load after an hour of quiet wrote every row in the folder: a full-table write storm that held
#: row locks across the whole request and collided with the import worker. The oldest rows are
#: refreshed first, so subsequent page loads rotate through the rest instead of starving them.
LAST_SEEN_REFRESH_LIMIT = 200

#: How long a discovery write waits for a row locked by a concurrent import. InnoDB's default
#: lock wait (50 s) is long enough for a Desk request to hit the web server's timeout; a ledger
#: refresh can wait for the next scan instead of blocking the page that long.
LEDGER_LOCK_WAIT_SECONDS = 5

#: An artifact claimed for import but never reported back — a worker that died, a queue that was
#: flushed — returns to the queue after this long. Without it a crash would hide a file forever.
STALE_IMPORT_HOURS = 6

FIELDS = (
	"name",
	"artifact_path",
	"path_key",
	"file_name",
	"folder",
	"state",
	"kind",
	"size",
	"modified_on",
	"fingerprint",
	"content_hash",
	"first_seen",
	"last_seen",
	"duplicate_of",
	"imported_on",
	"import_type",
	"import_job",
	"rows_total",
	"rows_processed",
	"rows_failed",
	"last_error",
	"reason",
)


def configured_folder() -> Path:
	"""The folder to scan: the site's configuration, or the conventional artifacts path."""

	value = getattr(frappe.conf, FOLDER_CONFIG_KEY, None) or DEFAULT_FOLDER
	return resolve_root(value)


def scan_budget() -> float:
	"""How long one scan may take, in seconds: the site's setting, or the default."""

	value = getattr(frappe.conf, SCAN_SECONDS_CONFIG_KEY, DEFAULT_SCAN_SECONDS)
	try:
		seconds = float(value)
	except (TypeError, ValueError):
		return DEFAULT_SCAN_SECONDS
	return max(0.0, seconds)


def scan_row_count_bytes() -> int:
	"""How large an artifact may be before the scan stops counting its rows (`0` = no limit)."""

	value = getattr(frappe.conf, ROW_COUNT_MB_CONFIG_KEY, DEFAULT_ROW_COUNT_MAX_MB)
	try:
		megabytes = float(value)
	except (TypeError, ValueError):
		megabytes = DEFAULT_ROW_COUNT_MAX_MB
	if megabytes <= 0:
		return 0
	return int(megabytes * 1024 * 1024)


def path_key(path: Any) -> str:
	"""A fixed-length key for a path, so a long path still has one unique column."""

	absolute = os.path.abspath(os.path.expanduser(str(path or "").strip()))
	return hashlib.sha256(absolute.encode("utf-8")).hexdigest()[:40]


def _get(key: str) -> dict[str, Any] | None:
	names = frappe.get_all(DOCTYPE, filters={"path_key": key}, pluck="name", limit=1)
	if not names:
		return None
	return frappe.db.get_value(DOCTYPE, names[0], list(FIELDS), as_dict=True)


def _by_name(name: str) -> dict[str, Any] | None:
	if not name or not frappe.db.exists(DOCTYPE, name):
		return None
	return frappe.db.get_value(DOCTYPE, name, list(FIELDS), as_dict=True)


def _create(values: dict[str, Any], *, commit: bool = False) -> str:
	document = frappe.get_doc({"doctype": DOCTYPE, **values})
	document.insert(ignore_permissions=True)
	if commit:
		_commit()
	return document.name


def _is_lock_conflict(exc: BaseException | None) -> bool:
	"""True when a failed statement can succeed once the concurrent writer lets go.

	MariaDB reports 1205 (lock wait timeout) and 1213 (deadlock) as OperationalError, which
	Frappe wraps in QueryTimeoutError / QueryDeadlockError. Both are lost statements, not bad
	data: walking the exception chain catches either shape without importing MySQLdb.
	"""

	seen: set[int] = set()
	while exc is not None and id(exc) not in seen:
		seen.add(id(exc))
		code = getattr(exc, "errno", None)
		if code is None and exc.args:
			code = exc.args[0]
		if code in (1205, 1213):
			return True
		name = type(exc).__name__
		text = str(exc).lower()
		if ("Error" in name or "Timeout" in name or "Deadlock" in name) and (
			"lock wait timeout" in text or "deadlock found" in text
		):
			return True
		exc = exc.__cause__
	return False


def _commit() -> None:
	commit = getattr(frappe.db, "commit", None)
	if callable(commit):
		commit()


def _owns_transaction() -> bool:
	"""True when a rollback here would discard nothing but this call's own writes."""

	db = frappe.db
	return not (
		getattr(db, "transaction_writes", 0)
		or getattr(db, "before_commit", None)
		or getattr(db, "after_commit", None)
	)


def _update(
	name: str, values: dict[str, Any], *, commit: bool = False, critical: bool = True
) -> bool:
	"""Write one row, returning whether the database took it.

	`commit` is set on the discovery path, which owns its transaction: each row is committed as
	it is written, so its row lock is released before the next row rather than held until the end
	of the page load. A lock-wait timeout or deadlock on one row then costs only that row — a
	refresh of `last_seen` is simply left for the next scan — instead of turning the whole page
	load into a 500.
	"""

	if not values:
		return True
	try:
		frappe.db.set_value(DOCTYPE, name, values, update_modified=False)
	except Exception as exc:
		if not _is_lock_conflict(exc):
			raise
		if commit and critical:
			rollback = getattr(frappe.db, "rollback", None)
			if callable(rollback):
				try:
					rollback()
				except Exception:
					pass
			try:
				frappe.db.set_value(DOCTYPE, name, values, update_modified=False)
			except Exception as retry:
				if not _is_lock_conflict(retry):
					raise
				return False
			_commit()
			return True
		return False
	if commit:
		_commit()
	return True


def _candidate_values(candidate: dict[str, Any], now: str) -> dict[str, Any]:
	return {
		"artifact_path": candidate["path"],
		"path_key": path_key(candidate["path"]),
		"file_name": candidate["name"],
		"folder": candidate.get("folder") or "",
		"kind": candidate.get("kind") or "other",
		"size": cint(candidate.get("size")),
		"rows_total": cint(candidate.get("rows") or 0),
		"reason": candidate.get("reason") or "",
		"fingerprint": candidate.get("fingerprint") or "",
		"modified_on": _as_datetime(candidate.get("modified")),
		"first_seen": now,
		"last_seen": now,
	}


def _as_datetime(epoch: Any) -> str | None:
	"""A file's mtime as the site stores datetimes, in the site's own timezone."""

	if not epoch:
		return None
	try:
		return frappe.utils.get_datetime(datetime.fromtimestamp(float(epoch))).strftime("%Y-%m-%d %H:%M:%S")
	except (TypeError, ValueError, OSError, OverflowError):
		return None


def sync(
	report: dict[str, Any] | None = None, folder: Any = None, *, commit: bool = False
) -> dict[str, Any]:
	"""Reconcile the ledger with a scan of the folder, and report what changed.

	The scan is passed in when one was already made; otherwise it is taken here. Only files the scan
	found are touched, so a scan of a smaller folder cannot mark the rest of the ledger missing — a
	separate sweep does that, for the folder the site is configured with.

	Three things keep a page load cheap on a big folder: the rows arrive in one query instead of one
	per file, a file whose fingerprint and size still match its stored row is not opened at all, and
	the artifact's row count is read only for a file that is new or has moved — and only while the
	file is small enough for `COUNT(*)` to be cheaper than the wait. A file nobody touched costs a
	stat, a 128 KB read, and no database write at all. `commit` releases each row's lock as soon as
	it is written, for callers that own the transaction (the page load).
	"""

	root = scan_root(report, folder)
	scan_report = report if report is not None else scan_folder(root)
	now = now_datetime()
	by_key, partial = _rows_by_key()
	imported = _imported_by_fingerprint()
	# Rotate `last_seen` refreshes from the oldest rows first, and no more than a bounded slice
	# per page load: an idle folder must not become a full-table write storm.
	refresh_keys = {
		row["path_key"]
		for row in sorted(
			(
				row
				for row in by_key.values()
				if row.get("path_key") and _older_than(row.get("last_seen"), now, LAST_SEEN_REFRESH_HOURS)
			),
			key=lambda row: str(row.get("last_seen") or ""),
		)[:LAST_SEEN_REFRESH_LIMIT]
	}
	seen_keys = set()
	created = updated = deferred = 0
	for candidate in scan_report.get("candidates", []):
		key = path_key(candidate["path"])
		seen_keys.add(key)
		if candidate.get("deferred"):
			# The scan ran out of time before opening this file, so it has nothing to say about it:
			# the row keeps the state it had, and a file never seen before waits for the next scan.
			continue
		existing = by_key.get(key)
		if existing is None and partial:
			# More rows than one query should carry: ask for this one directly rather than call a
			# file new because the batch did not reach it.
			existing = _get(key)
		fingerprint = candidate.get("fingerprint") or ""
		fingerprint_changed = bool(fingerprint) and (
			existing is None or fingerprint != existing.get("fingerprint")
		)
		values = _candidate_values(candidate, now)
		if existing is None:
			duplicate = _twin_from(imported, fingerprint, key)
			values["state"] = UNSUPPORTED if not is_importable(candidate) else DISCOVERED
			if duplicate:
				values["state"] = IMPORTED
				values["duplicate_of"] = duplicate
				values["imported_on"] = now
			_create(values, commit=commit)
			created += 1
			continue
		changes = {
			"size": values["size"],
			"reason": values["reason"],
			"kind": values["kind"],
			"folder": values["folder"],
			"last_seen": now,
			"modified_on": values["modified_on"],
		}
		if candidate.get("rows") is not None:
			changes["rows_total"] = values["rows_total"]
		state = existing["state"]
		if fingerprint_changed:
			changes["fingerprint"] = fingerprint
		if not is_importable(candidate):
			# A file that stops being a readable database is not offered, whatever it was before.
			if state not in (IMPORTED, IMPORTING):
				changes["state"] = UNSUPPORTED
		elif fingerprint_changed and state in SETTLED_STATES:
			# A newer copy of a file already imported: offer it again, deliberately.
			changes["state"] = CHANGED
			changes["content_hash"] = None
		elif fingerprint and state == MISSING:
			changes["state"] = IMPORTED if existing.get("imported_on") else DISCOVERED

		changed = {
			field: value
			for field, value in changes.items()
			if field != "last_seen" and str(existing.get(field) or "") != str(value or "")
		}
		if not changed:
			if key not in refresh_keys:
				# Nothing about the file moved, so the row is left alone: `modified` stays at the
				# moment it really changed, which is what the stale-claim check and the list view
				# both read.
				continue
			# Informational only: a busy ledger simply refreshes this marker next time.
			_update(existing["name"], {"last_seen": now}, commit=commit, critical=False)
			continue
		changed["last_seen"] = now
		if "state" in changed:
			updated += 1
		if not _update(existing["name"], changed, commit=commit):
			deferred += 1
	return {
		"root": scan_report.get("root") or str(root),
		"created": created,
		"deferred": deferred,
		"updated": updated,
		"seen": len(seen_keys),
		"truncated": bool(scan_report.get("truncated")),
		"truncated_reason": scan_report.get("truncated_reason") or "",
		"seconds": scan_report.get("seconds") or 0.0,
	}


def scan_folder(folder: Any = None) -> dict[str, Any]:
	"""Scan the folder the way a page load should: bounded, and told what the ledger already knows.

	The ledger's rows go into the scan, so a file whose fingerprint and size still match is not
	opened at all — a folder of two hundred multi-gigabyte artifacts then costs a stat and two short
	reads each instead of two hundred `sqlite3` connections — and the row count is read only where
	`COUNT(*)` is cheaper than the wait.
	"""

	root = resolve_root(folder if folder is not None else configured_folder())
	by_key, _partial = _rows_by_key()
	known = {
		row["artifact_path"]: row
		for row in by_key.values()
		if row.get("fingerprint") and row.get("kind") and row.get("artifact_path")
	}
	return scan(
		root,
		count_rows=True,
		count_rows_max_bytes=scan_row_count_bytes(),
		time_budget=scan_budget(),
		reuse=known,
	)


def scan_root(report: dict[str, Any] | None, folder: Any = None) -> Path:
	"""The folder this scan covers: the one in the report, the one asked for, or the configured one."""

	if report and report.get("root"):
		return resolve_root(report["root"])
	return resolve_root(folder if folder is not None else configured_folder())


def _rows_by_key() -> tuple[dict[str, dict[str, Any]], bool]:
	"""Every ledger row in one query, keyed by path, and whether the batch may be incomplete."""

	rows = frappe.get_all(DOCTYPE, fields=list(FIELDS), limit=LEDGER_BATCH_LIMIT)
	return {row["path_key"]: row for row in rows if row.get("path_key")}, len(rows) >= LEDGER_BATCH_LIMIT


def _imported_by_fingerprint() -> dict[str, tuple[str, str]]:
	"""Fingerprint to (row name, path key) for everything already imported, in one query."""

	rows = frappe.get_all(
		DOCTYPE,
		filters={"state": ("in", [IMPORTED, IMPORTING])},
		fields=["name", "path_key", "fingerprint"],
		limit=LEDGER_BATCH_LIMIT,
	)
	return {
		row["fingerprint"]: (row["name"], row.get("path_key") or "") for row in rows if row.get("fingerprint")
	}


def _twin_from(imported: dict[str, tuple[str, str]], fingerprint: str, key: str) -> str | None:
	"""The already-imported row that holds this content somewhere else, if any."""

	if not fingerprint:
		return None
	twin = imported.get(fingerprint)
	if not twin or twin[1] == key:
		return None
	return twin[0]


def sweep(folder: Any = None, *, commit: bool = False) -> dict[str, Any]:
	"""Mark the rows whose file is gone, and restore the ones that came back.

	The scan only sees what is there, so absence is decided here: every row under this folder that the
	scan did not find is looked at on disk. That is also what makes a deleted artifact visible on the
	Desk instead of silently staying "Imported". `commit` releases each row's lock as it is written.
	"""

	root = resolve_root(folder if folder is not None else configured_folder())
	report = scan(root, describe_files=False)
	seen = {path_key(candidate["path"]) for candidate in report["candidates"]}
	missing = restored = stalled = deferred = 0
	rows = frappe.get_all(
		DOCTYPE,
		filters={"state": ("in", [*READY_STATES, QUEUED, IMPORTED, IMPORTING])},
		fields=["name", "artifact_path", "path_key", "state", "imported_on", "fingerprint", "modified"],
		limit=10000,
	)
	for row in rows:
		if row["state"] in RESERVED_STATES:
			if _stale(row.get("modified")):
				if _update(
					row["name"],
					{
						"state": IMPORTED if row.get("imported_on") else DISCOVERED,
						"import_job": "",
						"last_error": _("The import did not report back; the artifact is ready again")
						if row["state"] == IMPORTING
						else _("The queued import never started; the artifact is ready again"),
					},
					commit=commit,
				):
					stalled += 1
				else:
					deferred += 1
			continue
		path = Path(row["artifact_path"])
		inside = os.path.abspath(str(path)).startswith(str(root))
		if inside and not path.is_file():
			if row["state"] != MISSING:
				if _update(row["name"], {"state": MISSING}, commit=commit):
					missing += 1
				else:
					deferred += 1
			continue
		if row["state"] == MISSING and path.is_file():
			here = quick_fingerprint(path)
			state = IMPORTED if row.get("imported_on") else DISCOVERED
			changes = {"state": state, "last_seen": now_datetime()}
			if here and here != row.get("fingerprint"):
				changes["fingerprint"] = here
				changes["state"] = CHANGED
			if _update(row["name"], changes, commit=commit):
				restored += 1
			else:
				deferred += 1
	return {
		"root": str(root),
		"missing": missing,
		"restored": restored,
		"stalled": stalled,
		"deferred": deferred,
		"present": len(seen),
	}


def _older_than(moment_value: Any, now: Any, hours: float) -> bool:
	"""True when a stored timestamp is missing or older than `hours` — a refresh is due."""

	try:
		moment = get_datetime(moment_value)
	except (TypeError, ValueError):
		return True
	if not moment:
		return True
	try:
		return (now - moment).total_seconds() >= hours * 3600
	except TypeError:
		return True


def _stale(modified: Any) -> bool:
	"""True when a claimed import is older than a worker could plausibly still be running."""

	try:
		moment = get_datetime(modified)
	except (TypeError, ValueError):
		return True
	if not moment:
		return True
	return (now_datetime() - moment).total_seconds() > STALE_IMPORT_HOURS * 3600


def queue(folder: Any = None, refresh: bool = True) -> dict[str, Any]:
	"""What the Desk shows: the folder, its artifacts grouped by state, and the counts.

	`refresh` re-reads the disk. Without it the answer comes from the ledger alone — which is what
	the page asks for while it watches an import, so watching a folder cannot turn into a scan every
	few seconds on a mounted share.
	"""

	root = resolve_root(folder if folder is not None else configured_folder())
	report: dict[str, Any] = {
		"root": str(root),
		"exists": root.is_dir(),
		"truncated": False,
		"truncated_reason": "",
		"seconds": 0.0,
		"counts": {"files": 0},
	}
	deferred = 0
	if refresh:
		report = scan_folder(root)
		# The page load only reconciles the ledger, so it owns its transaction. Committing each
		# row as it is written releases its lock before the rest of the scan and before the import
		# worker needs it, and a short session lock wait keeps one busy row from hanging the page.
		commit_writes = _owns_transaction()
		try:
			with short_lock_wait(LEDGER_LOCK_WAIT_SECONDS):
				deferred += sync(report, folder=root, commit=commit_writes)["deferred"]
				deferred += sweep(root, commit=commit_writes)["deferred"]
		except Exception as exc:
			if not _is_lock_conflict(exc):
				raise
			deferred += 1
	rows = [
		row
		for row in frappe.get_all(
			DOCTYPE,
			fields=list(FIELDS),
			order_by="modified desc",
			limit=2000,
		)
		if _under(root, row["artifact_path"])
	]
	sections: dict[str, list[dict[str, Any]]] = {
		"ready": [],
		"queued": [],
		"imported": [],
		"missing": [],
		"unsupported": [],
	}
	for row in rows:
		item = _row_for_desk(row)
		state = row["state"]
		if state in READY_STATES:
			sections["ready"].append(item)
		elif state == QUEUED:
			sections["queued"].append(item)
		elif state in (IMPORTED, IMPORTING):
			sections["imported"].append(item)
		elif state == MISSING:
			sections["missing"].append(item)
		else:
			sections["unsupported"].append(item)
	# Biggest first — but a row count is only known for a file that was cheap to count, so the newest
	# artifact breaks the ties: what just arrived is what an operator is looking for.
	sections["ready"].sort(key=lambda item: item["file_name"].casefold())
	sections["ready"].sort(key=lambda item: item.get("modified_on") or "", reverse=True)
	sections["ready"].sort(key=lambda item: -cint(item.get("rows_total")))
	sections["missing"].sort(key=lambda item: item["file_name"].casefold())
	return {
		"folder": str(root),
		"configured": str(configured_folder()),
		"exists": bool(report.get("exists")),
		"truncated": bool(report.get("truncated")),
		"truncated_reason": report.get("truncated_reason") or "",
		"seconds": report.get("seconds") or 0.0,
		"deferred": deferred,
		# Shown by the import panel as a notice: the ledger caught up with the folder as far as
		# the database allowed, and the rest is left for the next scan rather than a 500.
		"error": _(
			"The import ledger is busy with a running import; some file details will refresh on the next scan."
		)
		if deferred
		else "",
		"sections": sections,
		"counts": {
			"discovered": len(sections["ready"]),
			"queued": len(sections["queued"]),
			"imported": len(sections["imported"]),
			"missing": len(sections["missing"]),
			"unsupported": len(sections["unsupported"]),
			"files_in_folder": report.get("counts", {}).get("files", 0) if refresh else len(rows),
		},
	}


def _under(root: Path, path: Any) -> bool:
	"""True when `path` is the folder itself or lives inside it, after normalisation."""

	candidate = os.path.abspath(os.path.expanduser(str(path or "")))
	base = str(root)
	return candidate == base or candidate.startswith(base.rstrip(os.sep) + os.sep)


def _row_for_desk(row: dict[str, Any]) -> dict[str, Any]:
	"""The row the Vue page renders: no stored value, and nothing that needs a second call."""

	return {
		"name": row["name"],
		"path": row["artifact_path"],
		"file_name": row["file_name"],
		"folder": row.get("folder") or "",
		"state": row["state"],
		"kind": row.get("kind") or "",
		"size": cint(row.get("size")),
		"rows_total": cint(row.get("rows_total")),
		"rows_processed": cint(row.get("rows_processed")),
		"rows_failed": cint(row.get("rows_failed")),
		"modified_on": str(row.get("modified_on") or ""),
		"imported_on": str(row.get("imported_on") or ""),
		"import_job": row.get("import_job") or "",
		"duplicate_of": row.get("duplicate_of") or "",
		"reason": row.get("reason") or "",
		"last_error": row.get("last_error") or "",
		"fingerprint": (row.get("fingerprint") or "")[:12],
	}


def claim(name: str, import_type: str = "upsert", job_key: str | None = None) -> dict[str, Any]:
	"""Take a row for import: verify the file is still the one that was scanned, then mark it.

	The fingerprint is checked again here because the folder is the operator's: a file that changed
	between the scan and the click must not be imported under the old description.

	`job_key` is the queued job asking. A row reserved for another job is refused, so two jobs cannot
	import the same file; a row reserved for this one is claimed, which is the moment its state moves
	from `Queued` to `Importing` — one file at a time, for as long as the import really runs.
	"""

	row = _by_name(name)
	if row is None:
		frappe.throw(_("That artifact is not in the import ledger"), frappe.DoesNotExistError)
	if row["state"] == IMPORTING:
		frappe.throw(_("This artifact is already being imported"), frappe.ValidationError)
	if row["state"] == QUEUED and job_key and row.get("import_job") != job_key:
		frappe.throw(_("This artifact is already queued for import"), frappe.ValidationError)
	path = Path(row["artifact_path"])
	if not path.is_file():
		_update(name, {"state": MISSING})
		frappe.throw(
			_("The file is no longer in its folder: {0}").format(row["artifact_path"]),
			frappe.ValidationError,
		)
	current = quick_fingerprint(path)
	changes: dict[str, Any] = {
		"state": IMPORTING,
		"import_type": import_type,
		"last_seen": now_datetime(),
	}
	if current and row.get("fingerprint") and current != row["fingerprint"]:
		changes["fingerprint"] = current
		changes["content_hash"] = None
	_update(name, changes)
	return {**row, **{key: value for key, value in changes.items() if value is not None}}


def reserve(names: list[str], job_key: str) -> list[str]:
	"""Hand the rows to a queued job, and return the ones it actually got.

	A row that is already imported, already queued, or not ready is simply not in the answer: the job
	imports what it was given and nothing else.
	"""

	reserved = []
	for name in names or []:
		row = _by_name(name)
		if row is None or row["state"] not in READY_STATES:
			continue
		_update(name, {"state": QUEUED, "import_job": job_key, "last_error": ""})
		reserved.append(name)
	return reserved


def claimed_row(name: str, job_key: str | None = None) -> dict[str, Any] | None:
	"""The stored row for an artifact a queued job has already claimed, if it still is claimed."""

	row = _by_name(name)
	if row is None or row["state"] != IMPORTING:
		# A queued job may arrive before its claim, or after a resume: the row is still its own.
		if row is None or row["state"] != QUEUED:
			return None
		if job_key and row.get("import_job") != job_key:
			return None
	return row


def complete(name: str, status: dict[str, Any]) -> None:
	"""Record how an import ended, with counts and a value-free reason."""

	state = str(status.get("state") or "")
	rows = {
		"import_job": status.get("job_id") or "",
		"rows_processed": cint(status.get("processed")),
		"rows_failed": cint(status.get("failed")),
		"rows_total": cint(status.get("total")) or None,
		"import_type": status.get("import_type") or None,
	}
	if state in ("completed", "completed_with_errors"):
		rows["state"] = IMPORTED
		rows["imported_on"] = now_datetime()
		rows["last_error"] = ""
	else:
		rows["state"] = FAILED
		rows["last_error"] = str(status.get("error") or _("The import did not finish"))[:500]
	_update(name, {key: value for key, value in rows.items() if value is not None})


def fail(name: str, message: str) -> None:
	_update(name, {"state": FAILED, "last_error": str(message or "")[:500]})


def restore_after_dry_run(name: str, job_id: str) -> None:
	"""A dry run read the file but wrote nothing, so the artifact stays ready to import."""

	_update(name, {"state": DISCOVERED, "import_job": job_id or ""})


def forget(name: str) -> None:
	"""Drop a row so the file is offered again, for example after a deliberate re-import."""

	row = _by_name(name)
	if row is None:
		frappe.throw(_("That artifact is not in the import ledger"), frappe.DoesNotExistError)
	if row["state"] == IMPORTING:
		frappe.throw(_("This artifact is being imported"), frappe.ValidationError)
	frappe.delete_doc(DOCTYPE, name, ignore_permissions=True, delete_permanently=True)


def ready_rows(folder: Any = None) -> list[dict[str, Any]]:
	"""Every row the queue would import now, newest file first."""

	queue_report = queue(folder)
	return [row for row in queue_report["sections"]["ready"] if row["state"] != UNSUPPORTED]


def detail(name: str) -> dict[str, Any]:
	"""One artifact's description, re-read from the file, plus what the ledger remembers."""

	row = _by_name(name)
	if row is None:
		frappe.throw(_("That artifact is not in the import ledger"), frappe.DoesNotExistError)
	path = Path(row["artifact_path"])
	if not path.is_file():
		return {**_row_for_desk(row), "present": False, "description": None}
	description = describe(path)
	if description.get("kind") != DATAVAULT and row["state"] not in (IMPORTED, MISSING):
		_update(name, {"state": UNSUPPORTED, "reason": description.get("reason") or ""})
	return {
		**_row_for_desk(row),
		"present": True,
		"description": {
			"kind": description.get("kind"),
			"reason": description.get("reason"),
			"rows": description.get("rows"),
			"format": description.get("format"),
			"columns": description.get("columns"),
		},
	}
