"""How much of this server a database import may use, and why.

An import is one row at a time through the provider: a lookup, an insert, a few child
writes, and a savepoint around each row. That is CPU on the app server, memory for the
batch being committed, and a database connection per worker. How many of those may run
at once is a property of *this* machine, not of the artifact, so it is measured before a
job starts and reported with its reasons instead of being guessed.

Four independent ceilings apply, and the smallest wins:

* **CPU** — one lane per core. More lanes than cores only adds context switching; the
  work is CPU-bound in Python, not waiting on I/O alone.
* **Memory** — each lane holds one batch in memory (`LANE_MEMORY_MB` is generous for a
  500-row batch). A small container must not be pushed into swap by a wide import.
* **Database connections** — a lane keeps one open for its whole life, and the site
  needs its own for web requests, the scheduler, and other workers. Running the site out
  of connections is how a healthy import turns into a 500 on the login page.
* **Write contention** — the import reuses one value document per value, so lanes
  collide on the same rows by design. Past a handful of lanes the deadlock retry in
  ``datavault.api.transactions`` does more work than the extra lanes add, which is why
  the default ceiling is lower than the core count of a big server.

Everything here is read-only and best-effort: any probe that fails (no ``/proc``, an
exotic container, a database user that cannot read its own counters) is reported as
unknown and simply does not constrain the plan. Nothing here raises.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from datavault.translation import _

#: Hard ceiling, whatever the machine reports. Past this the contention and the retry
#: traffic dominate, and a mistake here is expensive on a production database.
MAX_LANES: int = 16

#: Ceiling used when the operator did not ask for a specific number and the resources
#: would allow more. Raising it past this is a deliberate choice, made in the field.
DEFAULT_LANE_CEILING: int = 8

#: Rough memory one lane needs while a batch of rows is in flight, in megabytes. A
#: 500-row batch of ordinary rows is a few megabytes; this is the allowance to be safe.
LANE_MEMORY_MB: int = 192

#: Connections to leave for the web workers, the scheduler, and the operator's own
#: ``bench`` session before the import counts what it may take.
DB_CONNECTION_HEADROOM: int = 4

#: Below this many connections the site is already tight; a single lane is the answer.
MIN_LANES: int = 1

# cgroup v2 exposes a limit as "<quota> <period>" or the literal word "max".
_UNLIMITED = "max"


def _read(path: str) -> str | None:
	"""Return a small control-file's contents, or ``None`` when it is not there."""

	try:
		return Path(path).read_text(encoding="utf-8", errors="replace").strip()
	except OSError:
		return None


def _number(text: str | None) -> float | None:
	try:
		value = float(str(text or "").strip())
	except (TypeError, ValueError):
		return None
	# cgroup v1 reports "no limit" as a huge sentinel (often 2**63-1).
	if value <= 0 or value > 1e15:
		return None
	return value


def cgroup_cpu_limit(read: Callable[[str], str | None] = _read) -> float | None:
	"""Return the container's CPU quota in cores, or ``None`` when unlimited."""

	# cgroup v2: "200000 100000" means two cores.
	quota = (read("/sys/fs/cgroup/cpu.max") or "").split()
	if len(quota) == 2 and quota[0] != _UNLIMITED:
		cores = (_number(quota[0]) or 0) / (_number(quota[1]) or 0 or 1)
		return cores or None
	# cgroup v1: two files instead of one.
	v1_quota = _number(read("/sys/fs/cgroup/cpu/cpu.cfs_quota_us"))
	v1_period = _number(read("/sys/fs/cgroup/cpu/cpu.cfs_period_us"))
	if v1_quota and v1_period:
		return v1_quota / v1_period
	return None


def cpu_cores(read: Callable[[str], str | None] = _read) -> int:
	"""Return how many cores this process may actually use, honouring a cgroup quota."""

	available = os.cpu_count() or 1
	limited = cgroup_cpu_limit(read)
	if limited:
		available = min(available, max(1, int(limited)))
	return max(1, int(available))


def memory_available_mb(read: Callable[[str], str | None] = _read) -> int | None:
	"""Return usable memory in megabytes, taking a container limit into account."""

	available: float | None = None
	for line in (read("/proc/meminfo") or "").splitlines():
		if line.startswith("MemAvailable:"):
			available = (_number(line.split()[1]) or 0) / 1024
			break
	# cgroup v2 publishes a limit and a current usage; the difference is usable.
	limit = _number(read("/sys/fs/cgroup/memory.max"))
	used = _number(read("/sys/fs/cgroup/memory.current"))
	if limit is None:
		limit = _number(read("/sys/fs/cgroup/memory/memory.limit_in_bytes"))
		used = _number(read("/sys/fs/cgroup/memory/memory.usage_in_bytes"))
	if limit:
		room = limit / (1024 * 1024) - (used or 0) / (1024 * 1024)
		available = room if available is None else min(available, room)
	if available is None:
		return None
	return max(0, int(available))


def database_connections() -> dict[str, Any]:
	"""Return the connection limit, the number in use, and what is left to spare.

	The engine-specific counters live in ``datavault.database``, which is the only place
	that knows which database a site runs. Anything that fails there — no framework, a
	user without the privilege to read the counters — leaves this unknown, and an unknown
	ceiling simply does not constrain the plan.
	"""

	unknown = {"engine": "", "limit": None, "in_use": None, "free": None}
	try:
		from datavault.database import connection_capacity

		return connection_capacity()
	except Exception:
		return unknown


def detect() -> dict[str, Any]:
	"""Measure the server: cores, memory, and database connections."""

	capacity = {
		"cpu_cores": cpu_cores(),
		"memory_available_mb": memory_available_mb(),
		"database": database_connections(),
	}
	return capacity


def _ceilings(capacity: Mapping[str, Any], ceiling: int) -> list[dict[str, Any]]:
	"""Return every ceiling on the lane count, with the reason it applies."""

	cores = max(1, int(capacity.get("cpu_cores") or 1))
	ceilings: list[dict[str, Any]] = [
		{"name": "cpu", "lanes": cores, "reason": _("{0} CPU cores").format(cores)},
	]
	memory = capacity.get("memory_available_mb")
	if memory is not None:
		ceilings.append(
			{
				"name": "memory",
				"lanes": max(1, int(memory) // LANE_MEMORY_MB),
				"reason": _("{0} MB free, {1} MB per lane").format(int(memory), LANE_MEMORY_MB),
			}
		)
	database = capacity.get("database") or {}
	free = database.get("free")
	if free is not None:
		ceilings.append(
			{
				"name": "connections",
				"lanes": max(1, int(free) - DB_CONNECTION_HEADROOM),
				"reason": _("{0} of {1} database connections free, {2} kept in reserve").format(
					int(free), database.get("limit"), DB_CONNECTION_HEADROOM
				),
			}
		)
	ceilings.append(
		{
			"name": "ceiling",
			"lanes": max(1, min(int(ceiling), MAX_LANES)),
			"reason": _("the {0}-lane ceiling").format(max(1, min(int(ceiling), MAX_LANES))),
		}
	)
	return ceilings


def plan(
	capacity: Mapping[str, Any],
	*,
	requested: int = 0,
	ceiling: int = DEFAULT_LANE_CEILING,
) -> dict[str, Any]:
	"""Return how many lanes to run, the reason for it, and every ceiling considered.

	``requested`` of 0 (or less) means "decide for me". A specific number is honoured
	up to ``MAX_LANES`` even when it is above what the resource ceiling would suggest —
	the operator may know something the probes cannot see — and the answer says why.
	"""

	ceilings = _ceilings(capacity or {}, ceiling)
	suggested = max(MIN_LANES, min(item["lanes"] for item in ceilings))
	# The smallest ceiling is what caps the plan, and is therefore what to raise first.
	binding = min(ceilings, key=lambda item: item["lanes"])
	wanted = int(requested or 0)
	if wanted > 0:
		lanes = max(MIN_LANES, min(wanted, MAX_LANES))
		reasons = [_("asked for {0} lanes").format(wanted)]
		if wanted > MAX_LANES:
			reasons[0] = _("asked for {0} lanes; {1} is the maximum").format(wanted, MAX_LANES)
		if lanes > suggested:
			reasons.append(
				_("more than this server suggests ({0}): the import will contend for the same values").format(
					suggested
				)
			)
	elif suggested <= MIN_LANES:
		lanes = MIN_LANES
		reasons = [_("one lane: this server has no room for more ({0})").format(binding["reason"])]
	else:
		lanes = suggested
		reasons = [_("{0} lanes, capped by {1}").format(lanes, binding["reason"])]
	return {
		"lanes": int(lanes),
		"auto": wanted <= 0,
		"suggested": int(suggested),
		"ceiling": max(1, min(int(ceiling), MAX_LANES)),
		"maximum": MAX_LANES,
		"binding": binding["name"],
		"reasons": reasons,
		"limits": ceilings,
	}


def describe(capacity: Mapping[str, Any] | None = None, *, requested: int = 0) -> dict[str, Any]:
	"""Return the detection and the plan together, as the page and the CLI show them."""

	capacity = capacity if capacity is not None else detect()
	return {**capacity, "plan": plan(capacity, requested=requested)}
