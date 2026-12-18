"""Spreadsheet serialization shared by Datavault's JSON API exports.

This module intentionally has no Frappe dependency.  The rules mirror Frappe's
CSV/XLSX writers: formula-like text is escaped or written as a literal string,
and XML-illegal control characters are removed from XLSX text.
"""

from __future__ import annotations

import csv
import io
import re
from typing import Any

FORMULA_TRIGGER_CHARS = ("=", "+", "-", "@", "\t", "\r")
ILLEGAL_CHARACTERS_RE = re.compile(
	r"[\000-\010]|[\013-\014]|[\016-\037]|\uFEFF|\uFFFE|\uFFFF|[\uD800-\uDFFF]"
)


def escape_formula_injection(value: Any) -> Any:
	"""Prefix formula-like text with a literal apostrophe, as Frappe CSV does."""

	if isinstance(value, str) and value.startswith(FORMULA_TRIGGER_CHARS):
		return "'" + value
	return value


def csv_content(rows: list[dict], columns: list[str], labels: dict[str, str]) -> str:
	"""Serialize rows with Frappe-compatible CSV quoting and formula escaping."""

	output = io.StringIO()
	writer = csv.writer(output, quoting=csv.QUOTE_NONNUMERIC)
	writer.writerow([escape_formula_injection(labels[fieldname]) for fieldname in columns])
	for row in rows:
		writer.writerow(
			[escape_formula_injection(row.get(fieldname)) for fieldname in columns]
		)
	return output.getvalue()


def _xlsx_text(value: Any) -> Any:
	if isinstance(value, str):
		return ILLEGAL_CHARACTERS_RE.sub("", value)
	return value


def xlsx_bytes(rows: list[dict], columns: list[str], labels: dict[str, str]) -> bytes:
	"""Return an XLSX workbook whose text cells are never spreadsheet formulas."""

	from openpyxl import Workbook

	workbook = Workbook()
	sheet = workbook.active
	sheet.title = "Datavault"
	sheet.append([_xlsx_text(labels[fieldname]) for fieldname in columns])
	for row in rows:
		sheet.append([_xlsx_text(row.get(fieldname)) for fieldname in columns])
	for row in sheet.iter_rows():
		for cell in row:
			# openpyxl initially classifies strings beginning with '=' as formulas.
			# Forcing the type after assignment writes them as literal strings.
			if isinstance(cell.value, str):
				cell.data_type = "s"

	output = io.BytesIO()
	workbook.save(output)
	return output.getvalue()
