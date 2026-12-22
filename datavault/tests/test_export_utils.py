"""Round-trip tests for Datavault's dependency-light spreadsheet writers."""

from __future__ import annotations

import csv
import io
import unittest

from datavault.export_utils import csv_content, xlsx_bytes
from datavault.import_utils import read_csv_rows


class ExportUtilityTests(unittest.TestCase):
	def test_csv_escapes_every_formula_trigger_without_trimming_passwords(self):
		values = ["=1+1", "+1+1", "-1+1", "@SUM(1,1)", "\t=1+1", "\r=1+1", "  secret  "]
		content = csv_content(
			[{"password": value} for value in values],
			["password"],
			{"password": "Password"},
		)
		parsed = list(csv.reader(io.StringIO(content)))
		self.assertEqual(parsed[0], ["Password"])
		self.assertEqual(
			[row[0] for row in parsed[1:]],
			[
				"'" + value if value.startswith(("=", "+", "-", "@", "\t", "\r")) else value
				for value in values
			],
		)
		self.assertEqual(parsed[-1][0], "  secret  ")

	def test_every_value_survives_a_csv_round_trip(self):
		values = ["=x", "'=x", "''=x", "'x", "''", " a ", "-1", "'\t", "'"]
		content = csv_content(
			[{"password": value} for value in values], ["password"], {"password": "Password"}
		)
		self.assertEqual([row[0] for row in read_csv_rows(content)[1:]], values)

	def test_csv_apostrophe_is_doubled_only_before_a_formula(self):
		content = csv_content(
			[{"password": "'=already-text"}, {"password": "'plain"}],
			["password"],
			{"password": "Password"},
		)
		parsed = list(csv.reader(io.StringIO(content)))
		self.assertEqual(parsed[1][0], "''=already-text")
		self.assertEqual(parsed[2][0], "'plain")

	def test_xlsx_writes_formula_like_values_and_whitespace_as_literal_text(self):
		try:
			from openpyxl import load_workbook
		except ImportError:
			self.skipTest("openpyxl is not installed")

		values = ["=1+1", "+1+1", "-1+1", "@SUM(1,1)", "\t=1+1", "\r=1+1", "'=1+1", "  secret  "]
		content = xlsx_bytes(
			[{"password": value} for value in values],
			["password"],
			{"password": "Password"},
		)
		workbook = load_workbook(io.BytesIO(content), data_only=False)
		sheet = workbook.active
		cells = [sheet.cell(row=index + 2, column=1) for index in range(len(values))]
		self.assertEqual([cell.value for cell in cells], values)
		self.assertTrue(all(cell.data_type == "s" for cell in cells))
		workbook.close()

	def test_xlsx_removes_illegal_xml_controls(self):
		try:
			from openpyxl import load_workbook
		except ImportError:
			self.skipTest("openpyxl is not installed")

		content = xlsx_bytes(
			[{"password": "before\x00after\x0b"}],
			["password"],
			{"password": "Password"},
		)
		workbook = load_workbook(io.BytesIO(content), data_only=False)
		cell = workbook.active.cell(row=2, column=1)
		self.assertEqual(cell.value, "beforeafter")
		self.assertEqual(cell.data_type, "s")
		workbook.close()


if __name__ == "__main__":
	unittest.main()
