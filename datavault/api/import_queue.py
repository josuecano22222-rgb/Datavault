"""The Desk's side of artifact discovery: list the folder, import what is in it, and record it.

The endpoints are thin on purpose. Discovery lives in `datavault.artifact_scan` (no Frappe), the
ledger in `datavault.import_ledger`, and the import itself in `datavault.db_import`; this module
authorises the caller, chooses between an inline run and a queued one, and makes sure the ledger
learns the outcome of a background import even though that import runs in another worker.

Every mutating endpoint takes the same permission the manual import takes, so a user who may not
import a database cannot import a folder of them.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import frappe

from datavault.db_import import DEFAULT_BATCH_SIZE, import_database
from datavault.import_ledger import (
	claim,
	claimed_row,
	complete,
	detail,
	fail,
	forget,
	queue,
	ready_rows,
	reserve,
	restore_after_dry_run,
)
from datavault.translation import _

#: The floor of a queued folder import's budget. The timeout itself follows the rows of the files a
#: request reserves: a fixed twelve hours killed a real import at 74%, and a folder can hold a
#: file with half a billion rows.
QUEUE_JOB_TIMEOUT = 60 * 60 * 12


def require_import_permission() -> None:
	"""The manual import's own permission check, whichever name this build exports.

	A folder import must ask exactly the question a typed path asks, so the check is not repeated
	here. 2.5.0 exports it as `require_import_permission`; earlier builds only have the private
	`_require_import_permission`, which is the same function — and an app updated by copying files
	over an older checkout can end up with this module newer than `db_import`. Reading the name at
	call time keeps that half-updated state working instead of failing every request with
	"cannot import name", which says nothing about what to do.
	"""

	# Resolved through `sys.modules` on every call: `from datavault import db_import` would hand
	# back whatever module object the package attributed first, even after `bench restart`-free
	# reloads (and in tests, after a stub replaced it).
	import importlib

	module = importlib.import_module("datavault.db_import")
	check = getattr(module, "require_import_permission", None) or getattr(
		module, "_require_import_permission", None
	)
	if check is None:
		frappe.throw(
			_(
				"This build is only partly updated: the import permission check is missing. "
				"Run bench update (or git pull in apps/datavault), then bench restart."
			),
			frappe.ValidationError,
		)
	check()


@frappe.whitelist()
def artifact_queue(folder: str | None = None, refresh: int = 1) -> dict[str, Any]:
	"""Every artifact in the import folder, grouped by what is left to do with it.

	`refresh` defaults to 1 because the folder is the source of truth: the page asks for the list and
	the list re-reads the disk. Passing 0 shows the ledger as it stands, which is what a poll during
	a long import wants.
	"""

	require_import_permission()
	return queue(folder=folder or None, refresh=bool(int(refresh or 0)))


@frappe.whitelist()
def artifact_detail(name: str) -> dict[str, Any]:
	"""One artifact, with its file re-read: rows, format marker, and whether it is still there."""

	require_import_permission()
	return detail(name)


@frappe.whitelist(methods=["POST"])
def import_artifacts(
	names: Any = None,
	import_type: str = "upsert",
	batch_size: int = DEFAULT_BATCH_SIZE,
	dry_run: int = 0,
	background: int = 1,
	folder: str | None = None,
) -> dict[str, Any]:
	"""Import the named artifacts — or every ready one — in the order the list shows them.

	The click **reserves** the rows for a job rather than claiming them all: they become `Queued`, and
	the worker claims each one as it actually starts it. That is what keeps the page honest on a
	folder of five hundred artifacts — one row says `Importing` at a time, the rest say `Queued` — and
	what makes a dead worker strand one file instead of five hundred. A second click finds nothing
	left to reserve, so it cannot import the same file twice.
	"""

	require_import_permission()
	wanted = _wanted_rows(names, folder)
	if not wanted:
		frappe.throw(_("There is nothing new to import in this folder"), frappe.ValidationError)

	if not int(background or 0):
		return _run_inline(wanted, import_type, batch_size, bool(int(dry_run or 0)))

	# Reserved before the job is queued: a second click, a second operator, or a page refresh while
	# the worker is starting all see a row that is already spoken for. A reservation that never
	# reports back is released by the ledger's stale sweep.
	job_key = frappe.generate_hash(length=12)
	reserved = reserve([row["name"] for row in wanted], job_key)
	if not reserved:
		frappe.throw(_("These artifacts are already queued for import"), frappe.ValidationError)
	frappe.enqueue(
		"datavault.api.import_queue.run_claimed_imports",
		artifacts=reserved,
		import_type=import_type,
		batch_size=int(batch_size or DEFAULT_BATCH_SIZE),
		dry_run=bool(int(dry_run or 0)),
		user=frappe.session.user,
		job_key=job_key,
		queue="long",
		# The ledger already counted these files, so the worker's limit follows their rows rather
		# than a fixed number of hours that a real import has already outgrown.
		timeout=_queue_timeout([row for row in wanted if row["name"] in set(reserved)]),
	)
	return {
		"queued": reserved,
		"count": len(reserved),
		"job_key": job_key,
		"dry_run": bool(int(dry_run or 0)),
		"import_type": import_type,
	}


def _queue_timeout(rows: Sequence[dict[str, Any]]) -> int:
	"""How long the worker that takes these files may run, following their rows.

	The ledger knows how many rows each file holds, so the budget is the same one a single import
	gets, over all of them — never less than the twelve hours a folder import used to be given.
	"""

	total = 0
	for row in rows:
		if not isinstance(row, Mapping):
			continue
		try:
			total += int(row.get("rows") or 0)
		except (TypeError, ValueError):
			continue
	# Read at call time, like the permission check: a build updated by copying files over an older
	# checkout may not have the budget helper yet, and a missing name must not fail the click.
	import importlib

	module = importlib.import_module("datavault.db_import")
	budget = getattr(module, "job_timeout_seconds", None)
	if budget is None:
		return QUEUE_JOB_TIMEOUT
	return max(QUEUE_JOB_TIMEOUT, int(budget(total)))


def _wanted_rows(names: Any, folder: str | None) -> list[dict[str, Any]]:
	"""The ledger rows this request may import: the named ones, or all that are ready."""

	requested = _names(names)
	available = ready_rows(folder or None)
	if requested:
		by_name = {row["name"]: row for row in available}
		unknown = [name for name in requested if name not in by_name]
		if unknown:
			frappe.throw(
				_("These artifacts are not ready to import: {0}").format(", ".join(sorted(unknown))),
				frappe.ValidationError,
			)
		return [by_name[name] for name in requested]
	return available


def _names(names: Any) -> list[str]:
	if isinstance(names, str):
		text = names.strip()
		if not text:
			return []
		if text.startswith("["):
			import json

			try:
				parsed = json.loads(text)
			except ValueError:
				return [text]
			if not isinstance(parsed, (list, tuple)):
				return [text]
			return [str(name).strip() for name in parsed if str(name).strip()]
		return [text]
	if isinstance(names, (list, tuple)):
		return [str(name).strip() for name in names if str(name).strip()]
	return []


def _run_inline(
	rows: list[dict[str, Any]], import_type: str, batch_size: int, dry_run: bool
) -> dict[str, Any]:
	"""Import now, in this request. A dry run reports what the files hold and changes nothing."""

	results = []
	for row in rows:
		results.append(_import_one(row["name"], import_type, batch_size, dry_run))
	return {"queued": [], "count": len(results), "dry_run": dry_run, "results": results}


def _import_one(
	name: str,
	import_type: str,
	batch_size: int,
	dry_run: bool,
	claimed: bool = False,
	job_key: str | None = None,
) -> dict[str, Any]:
	"""Import one artifact, and record how it ended.

	A queued run arrives with its row already claimed; an inline run claims here. Either way the row
	leaves `Importing` before this returns, so nothing is left looking busy.
	"""

	if claimed:
		row = _claimed_row(name)
		if row is None:
			return {"artifact": name, "state": "refused", "error": _("Unknown artifact")}
	else:
		try:
			row = claim(name, import_type, job_key=job_key)
		except Exception as error:
			return {"artifact": name, "state": "refused", "error": _safe(error)}
	try:
		status = import_database(
			source_path=row["artifact_path"],
			import_type=import_type,
			batch_size=batch_size,
			dry_run=dry_run,
			background=False,
		)
	except Exception as error:
		message = _safe(error)
		fail(name, message)
		return {"artifact": name, "state": "failed", "error": message}
	if dry_run:
		# A dry run must not make the file look imported: the operator still has to import it.
		restore_after_dry_run(name, status.get("job_id") or "")
		return {
			"artifact": name,
			"state": "dry_run",
			"total": status.get("total"),
			"job_id": status.get("job_id"),
		}
	complete(name, status)
	return {
		"artifact": name,
		"state": status.get("state"),
		"job_id": status.get("job_id"),
		"processed": status.get("processed"),
		"failed": status.get("failed"),
	}


def _claimed_row(name: str) -> dict[str, Any] | None:
	"""The ledger row a queued job looks up again in its own process."""

	try:
		return claimed_row(name)
	except Exception:
		return None


def _safe(error: BaseException) -> str:
	"""A message safe to store: the validation text, or the exception's own name."""

	from datavault.db_import import _safe_error

	try:
		return _safe_error(error)
	except Exception:
		return type(error).__name__


def run_claimed_imports(
	artifacts: list[str],
	import_type: str = "upsert",
	batch_size: int = DEFAULT_BATCH_SIZE,
	dry_run: bool = False,
	user: str | None = None,
	job_key: str | None = None,
) -> dict[str, Any]:
	"""The queued body: import the reserved artifacts one after another, recording each outcome.

	Each file is claimed here, not at the click, so a row is `Importing` only while it really is, and
	the file a dead worker strands is the file it was on.
	"""

	if user and frappe.session.user != user:
		frappe.throw(_("This import job belongs to another user"), frappe.PermissionError)
	results = []
	for name in artifacts or []:
		result = _import_one(
			name,
			import_type,
			int(batch_size or DEFAULT_BATCH_SIZE),
			bool(dry_run),
			claimed=False,
			job_key=job_key,
		)
		results.append(result)
		frappe.logger("datavault.import_queue").info(
			f"Datavault import folder: {name} ended as {result.get('state')}"
		)
	return {"count": len(results), "results": results}


@frappe.whitelist(methods=["POST"])
def forget_artifact(name: str) -> dict[str, Any]:
	"""Forget one row, so the file is offered again even though it was imported once."""

	require_import_permission()
	forget(name)
	return {"forgotten": name}
