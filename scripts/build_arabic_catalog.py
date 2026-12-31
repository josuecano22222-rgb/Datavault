#!/usr/bin/env python3
"""Regenerate `datavault/translations/ar.csv` from `datavault/locale/ar.po`.

Frappe v16 loads `translations/<lang>.csv` at runtime; the `.po` is the source it is built from
(and what `bench compile-po-to-mo` compiles). Keeping the two in step by hand is how a translated
string disappears, so this script does it and `--check` lets CI refuse a stale copy.

    python3 scripts/build_arabic_catalog.py          # rewrite the CSV
    python3 scripts/build_arabic_catalog.py --check  # exit 1 if it would change

The tests remain the authority on *content* (`datavault/tests/test_translation.py`): every UI string
has a row, no row is empty, placeholders and markup survive, and the CSV matches the PO.
"""

from __future__ import annotations

import csv
import io
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from datavault.tests.ui_strings import po_entries  # noqa: E402  (path set above)

CATALOG = ROOT / "datavault" / "locale" / "ar.po"
CSV = ROOT / "datavault" / "translations" / "ar.csv"


def render() -> str:
	entries = {entry["msgid"]: entry["msgstr"] for entry in po_entries(CATALOG.read_text(encoding="utf-8"))}
	buffer = io.StringIO()
	writer = csv.writer(buffer, lineterminator="\n")
	for message in sorted(message for message in entries if message):
		# Frappe strips what it reads, so the CSV carries the stripped translation.
		writer.writerow([message, entries[message].strip()])
	return buffer.getvalue()


def main(argv: list[str]) -> int:
	expected = render()
	current = CSV.read_text(encoding="utf-8") if CSV.is_file() else ""
	if "--check" in argv:
		if current != expected:
			print(f"{CSV.relative_to(ROOT)} is out of date: run scripts/build_arabic_catalog.py", file=sys.stderr)
			return 1
		print(f"{CSV.relative_to(ROOT)} matches {CATALOG.relative_to(ROOT)}")
		return 0
	CSV.write_text(expected, encoding="utf-8")
	rows = expected.count("\n")
	print(f"wrote {rows} rows to {CSV.relative_to(ROOT)}")
	return 0


if __name__ == "__main__":
	raise SystemExit(main(sys.argv[1:]))
