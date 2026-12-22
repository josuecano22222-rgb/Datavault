"""Spreadsheet serialization shared by Datavault's JSON API exports.

This module intentionally has no Frappe dependency.  The rules mirror Frappe's
CSV/XLSX writers: formula-like text is escaped or written as a literal string,
and XML-illegal control characters are removed from XLSX text.
"""

from __future__ import annotations

import csv
import io
import re
import zipfile
from typing import Any

# Frappe's ``make_xlsx`` converts HTML-looking cells to Markdown unless the sheet has
# this name.  Datavault values are literal text and must not be converted.
LITERAL_SHEET_NAME = "Data Export"

FORMULA_TRIGGER_CHARS = ("=", "+", "-", "@", "\t", "\r")
ILLEGAL_CHARACTERS_RE = re.compile(
	r"[\000-\010]|[\013-\014]|[\016-\037]|\uFEFF|\uFFFE|\uFFFF|[\uD800-\uDFFF]"
)


def escape_formula_injection(value: Any) -> Any:
	"""Prefix formula-like text with a literal apostrophe, as Frappe CSV does."""

	value = protect_csv_marker(value)
	if isinstance(value, str) and value.startswith(FORMULA_TRIGGER_CHARS):
		return "'" + value
	return value


def protect_csv_marker(value: Any) -> Any:
	"""Double an apostrophe that the importer would mistake for an escape marker.

	``=x`` is written as ``'=x``. A stored value that really is ``'=x`` must therefore be
	written as ``''=x``, or importing the file would change it to ``=x``.
	"""

	if (
		isinstance(value, str)
		and value.startswith("'")
		and value.lstrip("'").startswith(FORMULA_TRIGGER_CHARS)
	):
		return "'" + value
	return value


def csv_content(rows: list[dict], columns: list[str], labels: dict[str, str]) -> str:
	"""Serialize rows with Frappe-compatible CSV quoting and formula escaping."""

	output = io.StringIO()
	writer = csv.writer(output, quoting=csv.QUOTE_NONNUMERIC)
	writer.writerow([escape_formula_injection(labels[fieldname]) for fieldname in columns])
	for row in rows:
		writer.writerow([escape_formula_injection(row.get(fieldname)) for fieldname in columns])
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

	# XML parsers normalize literal carriage returns to line feeds, which would
	# alter a value such as ``"\\r=1+1"`` on an XLSX round trip. A numeric XML
	# character reference preserves the original character while remaining a
	# literal string cell (not a spreadsheet formula).
	literal_xlsx = io.BytesIO()
	with zipfile.ZipFile(io.BytesIO(output.getvalue()), "r") as source:
		with zipfile.ZipFile(literal_xlsx, "w", compression=zipfile.ZIP_DEFLATED) as target:
			for member in source.infolist():
				content = source.read(member.filename)
				if member.filename.startswith("xl/worksheets/") and member.filename.endswith(".xml"):
					content = content.replace(b"\r", b"&#13;")
				target.writestr(member, content)
	return literal_xlsx.getvalue()
