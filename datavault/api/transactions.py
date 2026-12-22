"""Recovery from transactions lost to a concurrent writer.

MariaDB and PostgreSQL both run Frappe under snapshot isolation. Two requests that
write the same row, or create the same value, cannot both finish: one of them has to
start again with a fresh snapshot. A deadlock also discards everything the losing
transaction wrote, so continuing inside it would silently drop earlier rows.
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable
from typing import Any, NoReturn

import frappe

from datavault.translation import _

MAX_ATTEMPTS = 6
_POSTGRES_SERIALIZATION_FAILURE = "40001"


class ConcurrentUpdateError(frappe.ValidationError):
	"""Another transaction won; nothing was saved and the caller may try again."""

	http_status_code = 409


def is_conflict(exc: BaseException | None) -> bool:
	"""Return whether a fresh transaction could succeed where this one failed."""

	seen: set[int] = set()
	while exc is not None and id(exc) not in seen:
		seen.add(id(exc))
		if isinstance(exc, (ConcurrentUpdateError, frappe.QueryDeadlockError)):
			return True
		if getattr(exc, "pgcode", None) == _POSTGRES_SERIALIZATION_FAILURE:
			return True
		exc = exc.__cause__ or exc.__context__
	return False


def rollback_to_savepoint(savepoint: str, exc: BaseException) -> None:
	"""Undo a savepoint without hiding the error that made it necessary."""

	try:
		frappe.db.rollback(save_point=savepoint)
	except Exception:
		# After a deadlock the server has already discarded the whole transaction,
		# savepoints included.
		if not is_conflict(exc):
			raise


def wait_before_retry(attempt: int) -> None:
	time.sleep(random.uniform(0.02, 0.05) * 2**attempt)


def discard_messages(count: int) -> None:
	"""Drop messages shown by an attempt that was undone and repeated."""

	log = getattr(frappe.local, "message_log", None)
	if isinstance(log, list):
		del log[count:]


def _owns_transaction() -> bool:
	"""Return whether a rollback would discard only this operation's own work."""

	return not (
		getattr(frappe.db, "transaction_writes", 1)
		or len(frappe.db.before_commit)
		or len(frappe.db.after_commit)
	)


def message_count() -> int:
	return len(getattr(frappe.local, "message_log", None) or [])


def run_with_retry(operation: Callable[[], Any]) -> Any:
	"""Run a write, repeating it in a new transaction when a concurrent one wins.

	The operation is repeated only when nothing else was written before it. Otherwise
	the rollback would discard the caller's work, so the conflict is reported instead.
	"""

	owner = _owns_transaction()
	messages = message_count()
	for attempt in range(MAX_ATTEMPTS):
		try:
			return operation()
		except Exception as exc:
			if not is_conflict(exc):
				raise
			if not owner or attempt == MAX_ATTEMPTS - 1:
				raise_conflict(exc)
		frappe.db.rollback()
		discard_messages(messages)
		wait_before_retry(attempt)


def raise_conflict(exc: BaseException) -> NoReturn:
	"""Report a lost transaction without the database's text, which can quote a value."""

	if isinstance(exc, ConcurrentUpdateError):
		raise exc
	raise ConcurrentUpdateError(
		_("Another user saved related data at the same moment. Nothing was saved; please try again.")
	) from None
