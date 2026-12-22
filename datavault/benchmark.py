"""Reproducible Datavault search benchmarks.

Run inside a bench, for example:
    bench execute datavault.benchmark.run_benchmark --size 10000 --iterations 7

No benchmark is executed by installation or migration.  Synthetic generation is
opt-in and rolled back; use a disposable site for large datasets.
"""

from __future__ import annotations

import json
import platform
import statistics
import time
from contextlib import contextmanager
from typing import Any

import frappe

from datavault.datavault_config import PRIMARY_DOCTYPE, TYPE_FIELDS, VALUE_FIELDS
from datavault.search.engine import execute_search
from datavault.search_query import SearchNode
from datavault.translation import _


def _percentile(values: list[float], percentile: float) -> float:
	if not values:
		return 0.0
	ordered = sorted(values)
	position = max(0, min(len(ordered) - 1, round((len(ordered) - 1) * percentile)))
	return ordered[position]


def _metrics(values: list[float]) -> dict[str, float]:
	return {
		"median_ms": round(statistics.median(values) * 1000, 3),
		"p95_ms": round(_percentile(values, 0.95) * 1000, 3),
		"p99_ms": round(_percentile(values, 0.99) * 1000, 3),
		"min_ms": round(min(values) * 1000, 3),
		"max_ms": round(max(values) * 1000, 3),
	}


@contextmanager
def _query_counter():
	original = frappe.db.sql
	counter = {"count": 0}

	def counted(*args, **kwargs):
		counter["count"] += 1
		return original(*args, **kwargs)

	frappe.db.sql = counted
	try:
		yield counter
	finally:
		frappe.db.sql = original


def _measure(operation, iterations: int) -> dict[str, Any]:
	# Warm the statement/permission metadata path before measuring.
	operation()
	times = []
	queries = []
	for _iteration in range(iterations):
		with _query_counter() as counter:
			started = time.perf_counter()
			operation()
			times.append(time.perf_counter() - started)
			queries.append(counter["count"])
	return {**_metrics(times), "queries_median": statistics.median(queries), "iterations": iterations}


def _insert_rows(doctype: str, columns: list[str], rows: list[dict]) -> None:
	from datavault.api.security import column_name, table_name

	for start in range(0, len(rows), 500):
		batch = rows[start : start + 500]
		params = {}
		values = []
		for row_index, row in enumerate(batch):
			placeholders = []
			for column in columns:
				key = f"p{start + row_index}_{column}"
				params[key] = row[column]
				placeholders.append(f"%({key})s")
			values.append("(" + ", ".join(placeholders) + ")")
		names = ", ".join(column_name(column) for column in columns)
		# Identifiers come from this module; every value is a bound parameter.
		sql = f"INSERT INTO {table_name(doctype)} ({names}) VALUES {', '.join(values)}"  # nosemgrep
		frappe.db.sql(sql, params)


def _refresh_statistics() -> None:
	"""Give PostgreSQL's planner statistics for the rows inserted above.

	Without them it assumes tiny tables and picks a plan hundreds of times slower
	than on a real site. MariaDB is skipped: ANALYZE TABLE commits the transaction,
	so the synthetic rows could no longer be rolled back.
	"""

	from datavault.api.security import table_name

	if frappe.db.db_type != "postgres":
		return
	for doctype in (PRIMARY_DOCTYPE, *(config[0] for config in VALUE_FIELDS.values())):
		frappe.db.sql(f"ANALYZE {table_name(doctype)}")  # nosemgrep


def _generate_synthetic(target: int, run_id: str) -> dict[str, list[str]]:
	"""Generate a disposable data set in the current transaction (never commit here)."""

	now = frappe.utils.now()
	names: dict[str, list[str]] = {field: [] for field in VALUE_FIELDS}
	specialized_rows: dict[str, list[dict]] = {field: [] for field in VALUE_FIELDS}
	# Values are mostly distinct on a real site, and searches have to go through them.
	per_field = max(100, target // 2)
	for field_index, (fieldname, (doctype, value_field, _search_alias, _field_label)) in enumerate(
		VALUE_FIELDS.items()
	):
		for index in range(per_field):
			name = f"DVBENCH-{run_id}-{field_index}-{index}"
			if fieldname == "email_address":
				value = f"user{index}@example.invalid"
			elif fieldname == "ipv4_or_ipv6":
				value = f"2001:db8::{index + 1:x}"
			elif fieldname == "password":
				value = f"synthetic-password-{run_id}-{index}"
			else:
				value = f"{fieldname}-{run_id}-{index}"
			names[fieldname].append(name)
			specialized_rows[fieldname].append(
				{
					"name": name,
					value_field: value,
					"creation": now,
					"modified": now,
					"modified_by": "Administrator",
					"owner": "Administrator",
					"docstatus": 0,
					"idx": 0,
				}
			)
		columns = ["name", value_field, "creation", "modified", "modified_by", "owner", "docstatus", "idx"]
		_insert_rows(doctype, columns, specialized_rows[fieldname])

	primary_rows = []
	types = list(TYPE_FIELDS)
	for index in range(target):
		combination_type = types[index % len(types)]
		row = {
			"name": f"DER-BENCH-{run_id}-{index:07d}",
			"naming_series": "DER-.####",
			"type": combination_type,
			"creation": now,
			"modified": now,
			"modified_by": "Administrator",
			"owner": "Administrator",
			"docstatus": 0,
			"idx": 0,
		}
		for fieldname in TYPE_FIELDS[combination_type]:
			row[fieldname] = names[fieldname][index % per_field]
		for fieldname in VALUE_FIELDS:
			row.setdefault(fieldname, None)
		primary_rows.append(row)
	columns = [
		"name",
		"naming_series",
		"type",
		*VALUE_FIELDS,
		"creation",
		"modified",
		"modified_by",
		"owner",
		"docstatus",
		"idx",
	]
	_insert_rows(PRIMARY_DOCTYPE, columns, primary_rows)
	_refresh_statistics()
	return {"run_id": run_id, "per_field": per_field}


def run_benchmark(
	size: int = 10000, iterations: int = 7, generate: bool = False, allow_large_generation: bool = False
) -> dict:
	"""Measure exact, prefix, partial, cross-type, combination, count and page queries."""

	if size not in {10000, 100000, 500000, 1000000}:
		frappe.throw(_("Benchmark size must be 10000, 100000, 500000, or 1000000"), frappe.ValidationError)
	if iterations < 1 or iterations > 101:
		frappe.throw(_("Iterations must be between 1 and 101"), frappe.ValidationError)
	if generate and size > 100000 and not allow_large_generation:
		frappe.throw(
			_("Large synthetic generation requires explicit allow_large_generation"), frappe.ValidationError
		)
	actual_size = frappe.db.count(PRIMARY_DOCTYPE)
	run_id = None
	if generate:
		if actual_size:
			frappe.throw(
				_("Synthetic generation requires an empty Datavault Entry table"), frappe.ValidationError
			)
		run_id = frappe.generate_hash(length=6)
		frappe.db.auto_commit_on_many_writes = 0
		_generate_synthetic(size, run_id)
		actual_size = size
	if actual_size < size:
		frappe.throw(
			_("Dataset has {0} entries; requested benchmark size is {1}").format(actual_size, size),
			frappe.ValidationError,
		)

	username = f"username-{run_id}-0" if run_id else "example"
	operations = {
		"exact": lambda: execute_search(
			"email:user0@example.invalid" if run_id else "email:example@example.invalid",
			mode="exact",
			page_size=25,
		),
		"prefix": lambda: execute_search(f"username:{username}", mode="prefix", page_size=25),
		"partial": lambda: execute_search("example", mode="partial", page_size=25),
		# What the search page sends: counting stops early.
		"partial_page": lambda: execute_search("example", mode="partial", page_size=25, exact_total=False),
		"cross_type": lambda: execute_search(
			"example",
			mode="partial",
			scopes=["url", "domain", "email", "username", "phone", "ip", "unknown"],
			page_size=25,
		),
		"count": lambda: execute_search("example", mode="partial", page_size=25, count_only=True),
		"pagination": lambda: execute_search("example", mode="partial", page=2, page_size=25),
	}
	if run_id:
		rare = f"name-{run_id}-{size // 2 - 1}"
		operations["partial_rare"] = lambda: execute_search(rare, mode="partial", exact_total=False)
		root = SearchNode(
			"and",
			children=(
				SearchNode("term", field="username", value=f"username-{run_id}-0"),
				SearchNode("term", field="password", value=f"synthetic-password-{run_id}-0"),
			),
		)
		operations["combination"] = lambda: execute_search(
			mode="exact", include_password=True, root=root, page_size=25
		)
	else:
		operations["combination"] = (
			lambda: None
		)  # Requires a disposable synthetic data set for a password combination.

	results = {
		name: _measure(operation, iterations)
		for name, operation in operations.items()
		if name != "combination" or run_id
	}
	result = {
		"status": "completed" if run_id or actual_size >= size else "not_run",
		"dataset_entries": actual_size,
		"requested_entries": size,
		"database": getattr(frappe.db, "db_type", "unknown"),
		"frappe_version": frappe.__version__,
		"python": platform.python_version(),
		"platform": platform.platform(),
		"iterations": iterations,
		"cache_state": "warm",
		"concurrency": "not_run_sequential_benchmark",
		"synthetic_rolled_back": bool(run_id),
		"run_id": run_id,
		"results": results,
		"notes": [
			"Partial searches use text indexes on PostgreSQL with pg_trgm; MariaDB reads all values.",
			"MariaDB reads rows of an open transaction several times slower; real sites have committed rows.",
			"Concurrent and frontend-rendering benchmarks require a bench/browser environment.",
		],
	}
	if run_id:
		frappe.db.rollback()
	return result


if __name__ == "__main__":
	import argparse

	parser = argparse.ArgumentParser(description=__doc__)
	parser.add_argument("--size", type=int, default=10000, choices=[10000, 100000, 500000, 1000000])
	parser.add_argument("--iterations", type=int, default=7)
	parser.add_argument("--generate", action="store_true")
	parser.add_argument("--allow-large-generation", action="store_true")
	args = parser.parse_args()
	print(
		json.dumps(
			run_benchmark(args.size, args.iterations, args.generate, args.allow_large_generation), indent=2
		)
	)
