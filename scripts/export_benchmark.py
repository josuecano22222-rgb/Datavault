#!/usr/bin/env python3
"""Time the export encoders at the documented ceiling, without a bench.

`datavault.api.exports.export_search_results` caps a request at 10,000 rows and base64-encodes
XLSX to carry it through Frappe's JSON API. That cap is the worst case an operator can ask for, so
this script builds 10,000 rows of realistic width and times the three encoders the endpoint uses:

    python3 scripts/export_benchmark.py            # CSV, XLSX, JSON at 10,000 rows
    python3 scripts/export_benchmark.py --rows 20000 --repeat 5

It measures **encoding only** — no database, no HTTP, no row-level permissions — so the numbers are
a floor for a real export, not a prediction of one. Values include formula-like text, control
characters and Arabic, which are the branches that make an encoder slow.
"""

from __future__ import annotations

import argparse
import base64
import json
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from datavault.export_utils import csv_content, xlsx_bytes

COLUMNS = ["name", "type", "url", "email_address", "username", "phone", "password", "creation"]
LABELS = {column: column.replace("_", " ").title() for column in COLUMNS}


def rows(count: int) -> list[dict]:
	sample = [
		"https://example.com/login?next=/dashboard&session=abcdef0123456789",
		"=SUM(A1:A9)",
		"user@example.com",
		"\u0627\u0644\u0645\u0633\u062a\u062e\u062f\u0645-\u0661\u0662\u0663",
		"+31 6 1234 5678",
		"pass\u0007word",
		"DER-0000001",
	]
	return [
		{
			"name": f"DER-{index:07d}",
			"type": "USERNAME_PASSWORD",
			"url": sample[index % len(sample)],
			"email_address": sample[(index + 2) % len(sample)],
			"username": f"user-{index}",
			"phone": sample[(index + 4) % len(sample)],
			"password": "correct horse battery staple",
			"creation": "2026-12-27 00:00:00.000000",
		}
		for index in range(count)
	]


def json_content(data: list[dict]) -> str:
	return json.dumps({"columns": COLUMNS, "rows": data}, ensure_ascii=False, indent=None)


def measure(name, function, repeat):
	samples = []
	payload = None
	for _ in range(repeat):
		start = time.perf_counter()
		payload = function()
		samples.append(time.perf_counter() - start)
	size = len(payload.encode("utf-8")) if isinstance(payload, str) else len(payload)
	return {
		"encoder": name,
		"median_ms": round(statistics.median(samples) * 1000, 1),
		"min_ms": round(min(samples) * 1000, 1),
		"bytes": size,
	}


def main() -> int:
	parser = argparse.ArgumentParser(description=__doc__)
	parser.add_argument("--rows", type=int, default=10_000)
	parser.add_argument("--repeat", type=int, default=3)
	args = parser.parse_args()

	data = rows(args.rows)
	results = [
		measure("CSV", lambda: csv_content(data, COLUMNS, LABELS), args.repeat),
		measure("XLSX (raw)", lambda: xlsx_bytes(data, COLUMNS, LABELS), args.repeat),
		measure(
			"XLSX (base64, as the API returns it)",
			lambda: base64.b64encode(xlsx_bytes(data, COLUMNS, LABELS)),
			args.repeat,
		),
		measure("JSON", lambda: json_content(data), args.repeat),
	]
	print(f"{args.rows:,} rows, {args.repeat} runs, encoding only (no database, no HTTP)")
	print(f"{'encoder':<40}{'median':>10}{'min':>10}{'payload':>12}")
	for result in results:
		print(
			f"{result['encoder']:<40}{result['median_ms']:>9} ms{result['min_ms']:>8} ms"
			f"{result['bytes'] / 1024:>10.0f} KB"
		)
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
