"""Unit tests for the artifact contract.

These run with plain ``python -m unittest`` and need no Frappe site: the contract is
the only place that describes the SQLite file, so a drift must fail here first.
"""

from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest

from datavault.datavault_config import VALUE_FIELDS
from datavault.db_import_contract import (
	ARTIFACT_COLUMNS,
	ARTIFACT_TABLE,
	ARTIFACT_VALUE_COLUMNS,
	REQUIRED_COLUMNS,
	missing_columns,
	row_reference,
	row_to_import,
)

# The column contract of `datavault organize` (record_parser), spelled out instead of
# derived so a change on either side fails loudly.
CLI_COLUMNS = (
	"row_id",
	"source_record_id",
	"source_path",
	"source_line",
	"entry_id",
	"naming_series",
	"type",
	"url_name",
	"domain_name",
	"email_address",
	"username",
	"phone",
	"password",
	"ipv4_or_ipv6",
	"unknown",
)


class ArtifactContractTests(unittest.TestCase):
	def test_table_and_columns_match_the_cli(self):
		self.assertEqual(ARTIFACT_TABLE, "frappe_import")
		self.assertEqual(ARTIFACT_COLUMNS, CLI_COLUMNS)

	def test_value_columns_follow_the_provider_field_order(self):
		self.assertEqual(ARTIFACT_VALUE_COLUMNS, tuple(VALUE_FIELDS))
		self.assertEqual(
			ARTIFACT_VALUE_COLUMNS,
			(
				"url_name",
				"domain_name",
				"email_address",
				"username",
				"phone",
				"password",
				"ipv4_or_ipv6",
				"unknown",
			),
		)

	def test_provenance_columns_are_optional(self):
		self.assertNotIn("source_path", REQUIRED_COLUMNS)
		self.assertNotIn("source_line", REQUIRED_COLUMNS)
		self.assertIn("row_id", REQUIRED_COLUMNS)

	def test_missing_columns_names_each_absent_required_column(self):
		columns = [column for column in ARTIFACT_COLUMNS if column != "source_path"]
		self.assertEqual(missing_columns(columns), [])
		self.assertEqual(
			missing_columns([column for column in columns if column != "entry_id"]), ["entry_id"]
		)
		self.assertEqual(missing_columns([]), list(REQUIRED_COLUMNS))

	def test_column_names_match_case_insensitively(self):
		self.assertEqual(missing_columns(column.upper() for column in ARTIFACT_COLUMNS), [])

	def test_row_to_import_maps_entry_id_and_keeps_the_type(self):
		payload = row_to_import(
			{
				"row_id": 1,
				"entry_id": "DER-0001",
				"naming_series": "DER-.####",
				"type": "EMAIL_PASSWORD",
				"email_address": "user@example.test",
				"password": "secret",
			}
		)
		self.assertEqual(
			payload,
			{
				"type": "EMAIL_PASSWORD",
				"naming_series": "DER-.####",
				"entry_name": "DER-0001",
				"email_address": "user@example.test",
				"password": "secret",
			},
		)
		self.assertNotIn("entry_id", payload)

	def test_row_to_import_drops_empty_cells_so_an_update_keeps_them(self):
		payload = row_to_import(
			{
				"row_id": 2,
				"entry_id": None,
				"naming_series": "",
				"type": "USERNAME_PASSWORD",
				"username": "alice",
				"password": "secret",
				"unknown": "",
			}
		)
		self.assertEqual(payload, {"type": "USERNAME_PASSWORD", "username": "alice", "password": "secret"})
		self.assertNotIn("entry_name", payload)

	def test_row_to_import_preserves_password_whitespace(self):
		payload = row_to_import({"type": "USERNAME_PASSWORD", "username": "alice", "password": "  secret  "})
		self.assertEqual(payload["password"], "  secret  ")

	def test_row_to_import_drops_blank_non_password_cells(self):
		# A blank username is an absent cell; a password's whitespace is its data, so it
		# reaches the provider exactly as the artifact holds it, like a spreadsheet cell.
		payload = row_to_import({"type": "USERNAME_PASSWORD", "username": "   ", "password": "   "})
		self.assertEqual(payload, {"type": "USERNAME_PASSWORD", "password": "   "})

	def test_row_to_import_coerces_numeric_cells(self):
		payload = row_to_import({"row_id": 3, "entry_id": 42.0, "phone": 1234567890.0})
		self.assertEqual(payload["entry_name"], "42")
		self.assertEqual(payload["phone"], "1234567890")

	def test_row_to_import_ignores_provenance_columns(self):
		payload = row_to_import(
			{
				"row_id": 4,
				"source_record_id": "record-4",
				"source_path": "/run/passwords.txt",
				"source_line": "17",
				"type": "USERNAME_PASSWORD",
				"username": "bob",
				"password": "secret",
			}
		)
		self.assertEqual(set(payload), {"type", "username", "password"})

	def test_row_to_import_accepts_sqlite_rows(self):
		with tempfile.TemporaryDirectory() as directory:
			path = os.path.join(directory, "artifact.sqlite")
			declarations = ", ".join(f'"{column}" TEXT' for column in ARTIFACT_COLUMNS)
			connection = sqlite3.connect(path)
			connection.execute(f"CREATE TABLE {ARTIFACT_TABLE} ({declarations})")
			connection.execute(
				f"INSERT INTO {ARTIFACT_TABLE} (row_id, entry_id, type, email_address, password) "
				"VALUES (7, 'DER-0007', 'EMAIL_PASSWORD', 'user@example.test', 'secret')"
			)
			connection.commit()
			connection.row_factory = sqlite3.Row
			row = connection.execute(f"SELECT * FROM {ARTIFACT_TABLE}").fetchone()
			connection.close()

			self.assertEqual(
				row_to_import(row),
				{
					"type": "EMAIL_PASSWORD",
					"entry_name": "DER-0007",
					"email_address": "user@example.test",
					"password": "secret",
				},
			)

	def test_row_reference_reports_provenance_without_values(self):
		reference = row_reference(
			{
				"row_id": 9,
				"source_record_id": "record-9",
				"source_path": "/run/passwords.txt",
				"source_line": 17,
				"password": "secret",
			}
		)
		self.assertEqual(
			reference,
			{
				"row_id": 9,
				"source_record_id": "record-9",
				"source_path": "/run/passwords.txt",
				"source_line": "17",
			},
		)
		self.assertNotIn("secret", str(reference))


if __name__ == "__main__":
	unittest.main()
