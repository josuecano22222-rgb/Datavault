"""The lookups a bulk import can answer from memory instead of from the database.

An import of a hundred million rows asks the same two questions over and over:

- "which specialised record holds this e-mail address (this password, this username)?" — asked once
  per value of every row, although the artifact repeats a few thousand distinct values millions of
  times;
- "which Entry does this row refer to?" — asked for every row, and for a row that cannot be matched
  the answer is the same failure every time the same identifying values come back.

Each of those is one or two queries, and over a network or a busy site a query is a millisecond or
more. The cache here answers them per **lane**: every lane already owns a thread, a connection and a
transaction, so a thread-local cache is private to it — no locking, no sharing, nothing to leak
between imports that run at the same time.

Two rules keep the answers honest:

- **Only answers that stay true are remembered.** A value record's link name does not change when the
  import writes; a *failure* to match an Entry is remembered only until the next write touches the
  Entries table, because a write is exactly what could make it stale. Misses are never remembered.
- **Nothing outside an import can see the cache.** `activated()` opens one for a lane or for an
  inline import; every other request in the process keeps reading the database, so a Desk page can
  never be served a value from someone else's import.

`stats()` is what the job's closing log line reports: how many questions the cache answered, which is
the honest measure of what it saved.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

#: How many answers one lane keeps. A lane imports one artifact at a time, and a folder of artifacts
#: usually shares its values, so this is generous without being unbounded: 50,000 entries of a name
#: and a short key is a few megabytes.
MAX_ENTRIES = 50_000


class LookupCache:
	"""Answers for one lane: link lookups that stay true, and target failures that are retracted."""

	def __init__(self, limit: int = MAX_ENTRIES):
		self.limit = max(1, int(limit))
		self._links: dict[tuple, str] = {}
		self._failures: dict[tuple, str] = {}
		self.hits = 0
		self.misses = 0
		self.retracted = 0

	def link(self, key: tuple) -> str | None:
		"""The record name this lane already found for a value, if it found one."""

		name = self._links.get(key)
		if name:
			self.hits += 1
			return name
		self.misses += 1
		return None

	def remember_link(self, key: tuple, name: str | None) -> None:
		"""Remember a link lookup that found a record. A miss is never remembered: another lane may
		be creating that very value right now, and a stale miss would turn a normal race into a
		failed row."""

		if not name:
			return
		if len(self._links) >= self.limit:
			# A lane's working set is smaller than the limit in practice; when it is not, dropping
			# the oldest quarter costs a few extra queries and keeps memory flat.
			for stale in list(self._links)[: self.limit // 4]:
				self._links.pop(stale, None)
		self._links[key] = name

	def failure(self, key: tuple) -> str | None:
		"""The failure this lane already got for a row's identifying values, if it is still valid."""

		message = self._failures.get(key)
		if message:
			self.hits += 1
			return message
		return None

	def remember_failure(self, key: tuple, message: str) -> None:
		if len(self._failures) >= self.limit:
			self._failures.clear()
		self._failures[key] = message

	def forget_failures(self) -> None:
		"""Called after a write: a row that failed to match may match now that the table moved."""

		if self._failures:
			self.retracted += len(self._failures)
			self._failures.clear()

	def stats(self) -> dict[str, Any]:
		return {
			"hits": self.hits,
			"misses": self.misses,
			"links": len(self._links),
			"retracted": self.retracted,
		}


#: One cache per thread. A lane thread is the unit the import already splits work into, and an inline
#: import runs in the request's own thread, so this is the same granularity in both cases.
_local = threading.local()


def current() -> LookupCache | None:
	"""The cache this thread is importing under, if it is importing at all."""

	return getattr(_local, "cache", None)


@contextmanager
def activated(limit: int = MAX_ENTRIES) -> Iterator[LookupCache]:
	"""Open a cache for the duration of a block, and close it even when the block raises."""

	previous = current()
	cache = LookupCache(limit)
	_local.cache = cache
	try:
		yield cache
	finally:
		_local.cache = previous
