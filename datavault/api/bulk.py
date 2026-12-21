"""Bulk Datavault operations using existing Frappe background-job infrastructure."""

from __future__ import annotations

import hashlib
import json
import time
from functools import partial
from typing import Any

import frappe

from datavault.api.entries import create_entry
from datavault.api.security import is_true, require_authentication
from datavault.api.transactions import MAX_ATTEMPTS, is_conflict, run_with_retry, wait_before_retry
from datavault.datavault_config import MAX_BULK_BATCH_SIZE
from datavault.translation import _


def _cache_key(job_id: str, suffix: str = "status") -> str:
	return f"datavault:bulk:{frappe.session.user}:{job_id}:{suffix}"


def _set_status(job_id: str, status: dict) -> None:
	# The timestamp lets a client recognize a job whose worker was killed.
	status["updated_at"] = int(time.time())
	frappe.cache().set_value(_cache_key(job_id), status, expires_in_sec=86400)


def _idempotency_token(value: Any) -> str:
	return hashlib.sha256(str(value).encode("utf-8")).hexdigest()


def _normalize_entries(entries: list[dict]) -> list[dict]:
	"""Copy entries and replace caller keys with opaque, retry-safe tokens."""

	normalized = []
	for entry in entries:
		item = dict(entry)
		key = item.pop("idempotency_key", None)
		if key is not None:
			if isinstance(key, (dict, list, tuple, set)):
				frappe.throw(_("Idempotency keys must be scalar values"), frappe.ValidationError)
			key = str(key).strip()
			if not key or len(key) > 200:
				frappe.throw(
					_("Idempotency keys must contain between 1 and 200 characters"), frappe.ValidationError
				)
			item["idempotency_key"] = _idempotency_token(key)
		normalized.append(item)
	return normalized


def _seal_entries(entries: list[dict]) -> str:
	"""Encrypt queued entries with the site's key.

	Redis keeps job arguments after the job ends, and Frappe copies them into the
	Error Log when a job crashes. Neither place may hold the plaintext values. This
	covers only the copy in transit; stored values are unaffected.
	"""

	from frappe.utils.password import encrypt

	return encrypt(json.dumps(entries, default=str))


def _open_entries(sealed: str | list[dict]) -> list[dict]:
	# Jobs queued before payloads were encrypted still carry a plain list.
	if isinstance(sealed, list):
		return sealed

	from frappe.utils.password import decrypt

	return json.loads(decrypt(sealed))


def _is_job_timeout(exc: Exception) -> bool:
	try:
		from rq.timeouts import JobTimeoutException
	except ImportError:
		return False
	return isinstance(exc, JobTimeoutException)


def _remember_after_commit(cache_key: str, entry_name: str) -> None:
	"""Record an idempotency key only once its entry is durably stored.

	A key written before the commit would outlive a rolled-back transaction, and a
	retry would then skip the lost entry.  Frappe discards pending callbacks on
	rollback, so the key and the entry stay consistent.
	"""

	frappe.db.after_commit.add(partial(frappe.cache().set_value, cache_key, entry_name, expires_in_sec=86400))


def _parse_entries(entries: Any) -> list[dict]:
	if isinstance(entries, str):
		try:
			entries = json.loads(entries)
		except (TypeError, ValueError):
			frappe.throw(_("Entries must be a JSON list"), frappe.ValidationError)
	if not isinstance(entries, list) or not entries or len(entries) > 1000:
		frappe.throw(_("Provide between 1 and 1000 entries"), frappe.ValidationError)
	if any(not isinstance(entry, dict) for entry in entries):
		frappe.throw(_("Every bulk entry must be an object"), frappe.ValidationError)
	return entries


def _batch_size(value: Any) -> int:
	try:
		value = int(value)
	except (TypeError, ValueError):
		frappe.throw(_("Invalid bulk batch size"), frappe.ValidationError)
	if value < 1 or value > MAX_BULK_BATCH_SIZE:
		frappe.throw(_("Invalid bulk batch size"), frappe.ValidationError)
	return value


def _create_batch(
	entries: list[dict], start: int, stop: int, job_id: str | None, seen_keys: set[str]
) -> list:
	"""Create one batch and return its failures.

	A conflict with another transaction is raised instead of being recorded against
	one row: the database may have discarded the batch's earlier rows as well.
	"""

	failures = []
	for index in range(start, stop):
		entry = dict(entries[index])
		# _normalize_entries has already hashed the caller's key once.
		token = entry.pop("idempotency_key", None)
		cache_key = f"datavault:bulk-entry:{frappe.session.user}:{token}"
		if token and (token in seen_keys or frappe.cache().get_value(cache_key)):
			continue
		try:
			result = create_entry(entry)
			if token:
				seen_keys.add(token)
				_remember_after_commit(cache_key, result["name"])
		except Exception as exc:
			if _is_job_timeout(exc) or is_conflict(exc):
				raise
			# The exception type is safe to log; its text could contain a value.
			frappe.logger("datavault.bulk").warning(
				f"Bulk entry {index} of job {job_id or 'inline'} failed: {type(exc).__name__}"
			)
			# Do not store exception text or the entry payload in progress metadata.
			failures.append(_failure(index))
	return failures


def _failure(index: int) -> dict:
	return {"index": index, "error": "Entry could not be created"}


def _run_job_batch(entries: list[dict], start: int, stop: int, job_id: str, seen_keys: set[str]) -> list:
	"""Create and commit one batch of a background job, repeating it after a conflict."""

	for attempt in range(MAX_ATTEMPTS):
		batch_keys = set(seen_keys)
		try:
			failures = _create_batch(entries, start, stop, job_id, batch_keys)
			# A job owns its transaction. Committing per batch keeps finished work and
			# means the reported progress never runs ahead of stored rows.
			frappe.db.commit()  # nosemgrep
		except Exception as exc:
			if not is_conflict(exc):
				raise
			frappe.db.rollback()
			wait_before_retry(attempt)
		else:
			seen_keys.update(batch_keys)
			return failures
	frappe.logger("datavault.bulk").warning(
		f"Bulk entries {start}-{stop - 1} of job {job_id} failed: repeated transaction conflicts"
	)
	return [_failure(index) for index in range(start, stop)]


def _process_entries(entries: list[dict], batch_size: int, job_id: str | None = None) -> dict:
	require_authentication()
	batch_size = _batch_size(batch_size)
	status = {"job_id": job_id, "state": "running", "total": len(entries), "processed": 0, "failures": []}
	seen_keys: set[str] = set()
	if job_id:
		_set_status(job_id, status)
	for start in range(0, len(entries), batch_size):
		stop = min(start + batch_size, len(entries))
		run_batch = _run_job_batch if job_id else _create_batch
		status["failures"].extend(run_batch(entries, start, stop, job_id, seen_keys))
		status["processed"] = stop
		if job_id:
			_set_status(job_id, status)
	status["state"] = "completed" if not status["failures"] else "completed_with_errors"
	if job_id:
		_set_status(job_id, status)
	return status


def _process_background(entries: str | list[dict], batch_size: int, user: str, bulk_job_id: str) -> dict:
	# Frappe's worker has already switched to the user who queued the job.
	if frappe.session.user != user:
		frappe.throw(_("This bulk job belongs to another user"), frappe.PermissionError)
	try:
		return _process_entries(_open_entries(entries), batch_size, bulk_job_id)
	except Exception:
		status = frappe.cache().get_value(_cache_key(bulk_job_id)) or {"job_id": bulk_job_id}
		status["state"] = "failed"
		_set_status(bulk_job_id, status)
		raise


@frappe.whitelist(methods=["POST"])
def bulk_create_entries(entries: Any, batch_size: int = 50, background: bool = False):
	"""Create entries in bounded batches, optionally through a Frappe long job.

	Clients can supply an ``idempotency_key`` on each entry. Retrying with the same
	key within 24 hours skips entries that were already stored.
	"""

	require_authentication()
	entries = _normalize_entries(_parse_entries(entries))
	batch_size = _batch_size(batch_size)
	background = is_true(background)
	if background:
		job_id = frappe.generate_hash(length=16)
		status = {"job_id": job_id, "state": "queued", "total": len(entries), "processed": 0, "failures": []}
		_set_status(job_id, status)
		frappe.enqueue(
			"datavault.api.bulk._process_background",
			entries=_seal_entries(entries),
			batch_size=batch_size,
			user=frappe.session.user,
			# Not ``job_id``: enqueue keeps that name for itself and would drop it.
			bulk_job_id=job_id,
			queue="long",
			timeout=3600,
		)
		return status
	return run_with_retry(lambda: _process_entries(entries, batch_size))


@frappe.whitelist()
def get_bulk_status(job_id: str):
	"""Return status metadata for the current user's background job only."""

	require_authentication()
	status = frappe.cache().get_value(_cache_key(job_id))
	if status is None:
		frappe.throw(_("Bulk job status was not found"), frappe.NotFoundError)
	return status


@frappe.whitelist(methods=["POST"])
def retry_failed_entries(entries: Any, batch_size: int = 50):
	"""Retry failed entries; reuse idempotency keys from the original submission."""

	require_authentication()
	return bulk_create_entries(entries, batch_size=batch_size, background=False)
