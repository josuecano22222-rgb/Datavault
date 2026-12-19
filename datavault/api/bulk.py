"""Bulk Datavault operations using existing Frappe background-job infrastructure."""

from __future__ import annotations

import hashlib
import json
from typing import Any

import frappe

from datavault.api.entries import create_entry
from datavault.api.security import is_true, require_authentication
from datavault.datavault_config import MAX_BULK_BATCH_SIZE
from datavault.translation import _


def _cache_key(job_id: str, suffix: str = "status") -> str:
	return f"datavault:bulk:{frappe.session.user}:{job_id}:{suffix}"


def _set_status(job_id: str, status: dict) -> None:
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


def _process_entries(entries: list[dict], batch_size: int, job_id: str | None = None) -> dict:
	require_authentication()
	batch_size = _batch_size(batch_size)
	status = {"job_id": job_id, "state": "running", "total": len(entries), "processed": 0, "failures": []}
	if job_id:
		_set_status(job_id, status)
	seen_keys: set[str] = set()
	for start in range(0, len(entries), batch_size):
		for index in range(start, min(start + batch_size, len(entries))):
			entry = dict(entries[index])
			idempotency_key = entry.pop("idempotency_key", None)
			if idempotency_key:
				# _normalize_entries has already hashed the caller's key once.
				token = idempotency_key
				cache_key = f"datavault:bulk-entry:{frappe.session.user}:{token}"
				existing = frappe.cache().get_value(cache_key)
				if existing:
					status["processed"] += 1
					continue
				if token in seen_keys:
					status["processed"] += 1
					continue
				seen_keys.add(token)
			try:
				result = create_entry(entry)
				if idempotency_key:
					frappe.cache().set_value(cache_key, result["name"], expires_in_sec=86400)
			except Exception:
				# Do not store exception text or the entry payload in progress metadata.
				status["failures"].append({"index": index, "error": "Entry could not be created"})
			status["processed"] += 1
		if job_id:
			_set_status(job_id, status)
			if frappe.flags.get("in_background_job"):
				frappe.db.commit()
	status["state"] = "completed" if not status["failures"] else "completed_with_errors"
	if job_id:
		_set_status(job_id, status)
	return status


def _process_background(entries: list[dict], batch_size: int, user: str, job_id: str) -> dict:
	previous_user = frappe.session.user
	frappe.set_user(user)
	try:
		frappe.flags.in_background_job = True
		return _process_entries(entries, batch_size, job_id)
	finally:
		frappe.flags.in_background_job = False
		frappe.set_user(previous_user)


@frappe.whitelist()
def bulk_create_entries(entries: Any, batch_size: int = 50, background: bool = False):
	"""Create entries in bounded batches, optionally through a Frappe long job.

	Clients can supply an ``idempotency_key`` on each entry. Retrying with the same
	key reuses the cached entry name instead of creating a duplicate.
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
			entries=entries,
			batch_size=batch_size,
			user=frappe.session.user,
			job_id=job_id,
			queue="long",
			timeout=3600,
		)
		return status
	return _process_entries(entries, batch_size)


@frappe.whitelist()
def get_bulk_status(job_id: str):
	"""Return status metadata for the current user's background job only."""

	require_authentication()
	status = frappe.cache().get_value(_cache_key(job_id))
	if status is None:
		frappe.throw(_("Bulk job status was not found"), frappe.NotFoundError)
	return status


@frappe.whitelist()
def retry_failed_entries(entries: Any, batch_size: int = 50):
	"""Retry failed entries; reuse idempotency keys from the original submission."""

	require_authentication()
	return bulk_create_entries(entries, batch_size=batch_size, background=False)
