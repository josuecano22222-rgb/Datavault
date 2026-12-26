"""Frappe-free contract for the SQLite artifact written by ``datavault organize``.

The Rust CLI explodes multi-value fields upstream, so its single ``frappe_import``
table holds one value per column per row.  This module names that table and its
columns, validates their presence, and projects a row onto the fieldnames the
existing import provider already understands.

It deliberately imports nothing from Frappe so the contract can be unit tested
with plain ``python -m unittest``, and so a schema drift is caught before a bench
site is involved.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any, Final

from datavault.datavault_config import VALUE_FIELDS

#: The one table in the artifact.
ARTIFACT_TABLE: Final = "frappe_import"

#: Value columns in the provider's field order (url first, unknown last).
ARTIFACT_VALUE_COLUMNS: Final = tuple(VALUE_FIELDS)

#: Provenance columns. They are reported with a failed row and never imported.
PROVENANCE_COLUMNS: Final = ("source_record_id", "source_path", "source_line")

#: Every column the CLI writes, in the order the CLI writes it.
ARTIFACT_COLUMNS: Final = (
	"row_id",
	"source_record_id",
	"source_path",
	"source_line",
	"entry_id",
	"naming_series",
	"type",
	*ARTIFACT_VALUE_COLUMNS,
)

#: Columns the reader refuses to work without. Provenance is optional so an
#: artifact trimmed for privacy still imports.
REQUIRED_COLUMNS: Final = (
	"row_id",
	"entry_id",
	"naming_series",
	"type",
	*ARTIFACT_VALUE_COLUMNS,
)

#: The provider's own name for the Entry ID column.
ENTRY_ID_COLUMN: Final = "entry_id"
ENTRY_ID_FIELDNAME: Final = "entry_name"

#: The CLI's own audit table, and the format marker it writes into it.
SUMMARY_TABLE: Final = "organize_summary"
FORMAT_KEY: Final = "format"
ARTIFACT_FORMAT: Final = "frappe_import/1"

#: Records the CLI could not turn into an import row, with a value-free reason.
SKIPPED_TABLE: Final = "import_skipped"
SKIPPED_REASONS: Final = ("missing_password", "missing_identifier")


def _mapping(row: Any) -> Mapping[str, Any]:
	"""Return a ``.get``-able view of a row.

	``sqlite3.Row`` supports ``keys()`` and indexing but not ``get``, so the reader
	can hand over its cursor rows unchanged.
	"""

	if isinstance(row, Mapping):
		return row
	if hasattr(row, "keys"):
		return {str(column): row[column] for column in row.keys()}
	return {}


def _text(value: Any) -> str:
	"""Render one cell as text without trimming password whitespace."""

	if value is None:
		return ""
	if isinstance(value, bytes):
		return value.decode("utf-8", "replace")
	if isinstance(value, bool):
		return "1" if value else "0"
	if isinstance(value, float) and value.is_integer():
		# SQLite may return a numeric affinity column as a float; an ID or phone
		# number must not gain a spurious ".0".
		return str(int(value))
	return str(value)


def missing_columns(columns: Iterable[str]) -> list[str]:
	"""Return the required artifact columns that ``columns`` does not provide."""

	present = {str(column).casefold() for column in columns}
	return [column for column in REQUIRED_COLUMNS if column.casefold() not in present]


def row_to_import(row: Any) -> dict[str, str]:
	"""Project one artifact row onto the import provider's fieldnames.

	Empty cells are dropped so that an update keeps the stored value, and
	``entry_id`` becomes the provider's ``entry_name``.  Provenance columns are
	never imported.  Whitespace is preserved for passwords and trimmed only to
	decide whether a non-password cell counts as present; the provider's own
	normalization still does the final trimming.
	"""

	data = _mapping(row)
	payload: dict[str, str] = {}

	combination_type = _text(data.get("type"))
	if combination_type:
		payload["type"] = combination_type
	naming_series = _text(data.get("naming_series"))
	if naming_series:
		payload["naming_series"] = naming_series
	entry_name = _text(data.get(ENTRY_ID_COLUMN))
	if entry_name:
		payload[ENTRY_ID_FIELDNAME] = entry_name

	for column in ARTIFACT_VALUE_COLUMNS:
		value = _text(data.get(column))
		if not value:
			continue
		if column != "password" and not value.strip():
			continue
		payload[column] = value
	return payload


def unsupported_format(marker: Any) -> str:
	"""Return the artifact's format marker when this reader cannot read it.

	The ``organize_summary`` table names the file's format, and the CLI bumps it when
	the meaning of a column changes rather than its name.  A file without the marker
	(a trimmed or hand-made artifact) is read as before; a marker this reader does not
	know is refused, because a silent misread would import the wrong value.
	"""

	found = _text(marker).strip()
	if not found or found.casefold() == ARTIFACT_FORMAT.casefold():
		return ""
	return found


def row_reference(row: Any) -> dict[str, Any]:
	"""Return the value-free identity of one row, for a failure report."""

	data = _mapping(row)
	row_id = data.get("row_id")
	reference: dict[str, Any] = {"row_id": int(row_id) if isinstance(row_id, int | float) else _text(row_id)}
	for column in PROVENANCE_COLUMNS:
		value = _text(data.get(column))
		if value:
			reference[column] = value
	return reference
