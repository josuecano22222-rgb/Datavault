import io
import unittest

from datavault.datavault_config import TYPE_FIELDS, VALUE_FIELDS
from datavault.export_utils import csv_content, xlsx_bytes
from datavault.import_utils import analyze_import_row, canonical_header, complete_import_row, read_csv_rows


class ImportAnalysisTests(unittest.TestCase):
	def test_supplied_headers_are_canonical(self):
		expected = {
			"Url Name": "url_name",
			"Domain Name": "domain_name",
			"Email Address": "email_address",
			"Username": "username",
			"Phone": "phone",
			"Password": "password",
			"Ipv4 OR Ipv6": "ipv4_or_ipv6",
			" Ipv4 OR Ipv6": "ipv4_or_ipv6",
			"Unknown": "unknown",
		}
		self.assertEqual({header: canonical_header(header) for header in expected}, expected)

	def test_every_existing_type_is_inferred_without_a_type_column(self):
		for combination_type, required in TYPE_FIELDS.items():
			with self.subTest(combination_type=combination_type):
				raw = {
					fieldname: "192.0.2.10" if fieldname == "ipv4_or_ipv6" else f"value-{fieldname}"
					for fieldname in required
				}
				analysis = analyze_import_row(raw)
				self.assertEqual(analysis.combination_type, combination_type)
				self.assertFalse(analysis.type_provided)
				self.assertEqual(analysis.errors, [])
				self.assertEqual(set(analysis.present_fields), set(required))

	def test_unknown_is_optional_and_does_not_change_inference(self):
		analysis = analyze_import_row(
			{
				"Username": "alice",
				"Password": "secret",
				"Unknown": "miscellaneous",
			}
		)
		self.assertEqual(analysis.combination_type, "USERNAME_PASSWORD")
		self.assertEqual(analysis.errors, [])
		self.assertEqual(analysis.values["unknown"], "miscellaneous")

	def test_multi_identifier_types_are_inferred_exactly(self):
		analysis = analyze_import_row(
			{
				"Url Name": "https://example.test/login",
				"Domain Name": "example.test",
				"Email Address": "user@example.test",
				"Username": "user-name",
				"Phone": "+1 555 0100",
				"Password": "safe-test-value",
				"Ipv4 OR Ipv6": "192.0.2.10",
			}
		)
		self.assertEqual(analysis.combination_type, "URL_DOMAIN_EMAIL_USERNAME_PHONE_PASSWORD_IP")
		self.assertEqual(analysis.errors, [])

		pair = analyze_import_row(
			{"Email Address": "user@example.test", "Username": "user-name", "Password": "safe-test-value"}
		)
		self.assertEqual(pair.combination_type, "EMAIL_USERNAME_PASSWORD")
		self.assertEqual(pair.errors, [])

	def test_url_domain_email_password_ip_row_is_inferred_exactly(self):
		analysis = analyze_import_row(
			{
				"Url Name": "https://example.test/login",
				"Domain Name": "example.test",
				"Email Address": "user@example.test",
				"Password": "safe-test-value",
				"Ipv4 OR Ipv6": "192.0.2.10",
				"Unknown": "optional",
			}
		)
		self.assertEqual(analysis.combination_type, "URL_DOMAIN_EMAIL_PASSWORD_IP")
		self.assertEqual(analysis.errors, [])
		self.assertIn("Inferred Datavault type: URL_DOMAIN_EMAIL_PASSWORD_IP", analysis.notes)

	def test_supplied_incomplete_row_reports_missing_password(self):
		analysis = analyze_import_row(
			{
				"Url Name": "https://accounts.example.test/register",
				"Domain Name": "example.test",
				"Email Address": "ethan.parker@example.test",
				"Username": "",
				"Phone": "",
				"Password": "",
				"Ipv4 OR Ipv6": "",
				"Unknown": "",
			}
		)
		self.assertEqual(analysis.combination_type, "URL_DOMAIN_EMAIL_PASSWORD")
		self.assertIn("Password is required", analysis.errors)
		self.assertNotIn("ethan.parker@example.test", " ".join(analysis.errors))

	def test_ambiguous_row_does_not_guess_a_type(self):
		analysis = analyze_import_row({"Url Name": "https://example.test"})
		self.assertIsNone(analysis.combination_type)
		self.assertTrue(any("could not determine a unique" in error.casefold() for error in analysis.errors))

	def test_explicit_type_still_validates_required_and_irrelevant_fields(self):
		analysis = analyze_import_row(
			{
				"Type": "email password",
				"Email Address": "alice@example.test",
				"Url Name": "https://example.test",
			}
		)
		self.assertEqual(analysis.combination_type, "EMAIL_PASSWORD")
		self.assertIn("Password is required", analysis.errors)
		self.assertIn("URL is not valid for this type", analysis.errors)

	def test_invalid_explicit_type_is_rejected(self):
		analysis = analyze_import_row({"Type": "not-a-type", "Username": "alice"})
		self.assertIsNone(analysis.combination_type)
		self.assertIn("Select a valid Datavault combination type", analysis.errors)

	def test_password_whitespace_is_preserved_and_not_echoed(self):
		analysis = analyze_import_row({"Username": "alice", "Password": "  plain-text  "})
		self.assertEqual(analysis.values["password"], "  plain-text  ")
		self.assertEqual(analysis.errors, [])

	def test_invalid_ip_does_not_echo_cell_value(self):
		analysis = analyze_import_row(
			{"Username": "alice", "Password": "secret", "Ipv4 OR Ipv6": "not-an-ip"}
		)
		self.assertIn("Enter a valid IPv4 or IPv6 address", analysis.errors)
		self.assertNotIn("not-an-ip", " ".join(analysis.errors))

	def test_duplicate_canonical_columns_are_reported(self):
		analysis = analyze_import_row({"Url Name": "one", "url_name": "two"})
		self.assertIn("Duplicate column for URL", analysis.errors)

	def test_frappe_unsaved_marker_is_ignored_during_row_analysis(self):
		analysis = analyze_import_row({"__unsaved": 1, "Username": "alice", "Password": "secret"})
		self.assertEqual(analysis.combination_type, "USERNAME_PASSWORD")
		self.assertEqual(analysis.errors, [])
		self.assertEqual(analysis.unsupported_columns, [])

	def test_empty_row_has_a_safe_error(self):
		analysis = analyze_import_row({})
		self.assertIsNone(analysis.combination_type)
		self.assertIn("At least one value is required to determine the Datavault type", analysis.errors)

	def test_entry_id_is_available_for_update_imports(self):
		analysis = analyze_import_row({"Entry ID": "DER-0001", "Username": "alice", "Password": "secret"})
		self.assertEqual(analysis.entry_name, "DER-0001")
		self.assertEqual(analysis.combination_type, "USERNAME_PASSWORD")

	def test_frappes_own_id_column_is_an_entry_id(self):
		analysis = analyze_import_row({"ID": "DER-0001", "Username": "alice", "Password": "secret"})
		self.assertEqual(analysis.entry_name, "DER-0001")
		self.assertEqual(analysis.errors, [])

	def test_partial_row_is_completed_from_the_stored_entry(self):
		stored = {"username", "password"}
		cases = (
			({"Password": "new"}, "USERNAME_PASSWORD", []),
			({"Phone": "+31"}, "USERNAME_PHONE_PASSWORD", []),
			({"Type": "PHONE_PASSWORD", "Phone": "+31"}, "PHONE_PASSWORD", []),
			({"Type": "PHONE_PASSWORD"}, "PHONE_PASSWORD", ["Phone is required"]),
			(
				{"Type": "USERNAME_PASSWORD", "Phone": "+31"},
				"USERNAME_PASSWORD",
				["Phone is not valid for this type"],
			),
		)
		for row, expected_type, errors in cases:
			with self.subTest(row=sorted(row)):
				analysis = analyze_import_row(row, partial=True)
				self.assertEqual(analysis.errors, [])
				complete_import_row(analysis, "USERNAME_PASSWORD", stored)
				self.assertEqual(analysis.combination_type, expected_type)
				self.assertEqual(analysis.errors, errors)

	def test_matching_generic_id_and_entry_id_are_allowed(self):
		analysis = analyze_import_row(
			{
				"ID": "DER-0001",
				"Entry ID": "DER-0001",
				"Username": "alice",
				"Password": "secret",
			}
		)
		self.assertEqual(analysis.entry_name, "DER-0001")
		self.assertEqual(analysis.errors, [])

	def test_conflicting_generic_id_and_entry_id_are_rejected(self):
		analysis = analyze_import_row(
			{
				"ID": "DER-0002",
				"Entry ID": "DER-0001",
				"Username": "alice",
				"Password": "secret",
			}
		)
		self.assertIn("Generic ID and Entry ID must match", analysis.errors)

	def test_all_value_fields_have_an_import_header(self):
		self.assertEqual(
			set(VALUE_FIELDS),
			{
				canonical_header(label)
				for label in (
					"Url Name",
					"Domain Name",
					"Email Address",
					"Username",
					"Phone",
					"Password",
					"Ipv4 OR Ipv6",
					"Unknown",
				)
			},
		)

	def test_csv_reader_preserves_whitespace_and_unescapes_formula_markers(self):
		content = 'Username,Password\r\nalice,"  secret  "\r\nbob,\'=1+1\r\n'
		rows = read_csv_rows(content)
		self.assertEqual(rows[1][1], "  secret  ")
		self.assertEqual(rows[2][1], "=1+1")

	def test_csv_sniffer_uses_frapples_default_delimiter_candidates(self):
		# Frappe defaults to comma, semicolon, tab, and pipe.  An unrelated
		# delimiter must fall back to the normal Excel dialect, not be auto-detected.
		rows = read_csv_rows("Username^Password\r\nalice^secret\r\n", use_sniffer=True)
		self.assertEqual(rows, [["Username^Password"], ["alice^secret"]])

	def test_csv_export_import_round_trip_preserves_password_values(self):
		values = ["  secret  ", "=1+1", "+1+1", "-1+1", "@SUM(1,1)", "\t=1+1", "\r=1+1"]
		content = csv_content(
			[{"Username": "alice", "Password": value} for value in values],
			["Username", "Password"],
			{"Username": "Username", "Password": "Password"},
		)
		rows = read_csv_rows(content)
		self.assertEqual([row[1] for row in rows[1:]], values)
		for row in rows[1:]:
			analysis = analyze_import_row({"Username": row[0], "Password": row[1]})
			self.assertEqual(analysis.values["password"], row[1])
			self.assertFalse(analysis.errors)

	def test_xlsx_export_import_round_trip_preserves_literal_password_cells(self):
		try:
			from openpyxl import load_workbook
		except ImportError:
			self.skipTest("openpyxl is not installed")

		values = ["  secret  ", "=1+1", "'=1+1", "\t=1+1", "\r=1+1"]
		content = xlsx_bytes(
			[{"Username": "alice", "Password": value} for value in values],
			["Username", "Password"],
			{"Username": "Username", "Password": "Password"},
		)
		workbook = load_workbook(io.BytesIO(content), data_only=True, read_only=True)
		rows = list(workbook.active.iter_rows(values_only=True))
		workbook.close()
		self.assertEqual([row[1] for row in rows[1:]], values)
		for row in rows[1:]:
			analysis = analyze_import_row({"Username": row[0], "Password": row[1]})
			self.assertEqual(analysis.values["password"], row[1])
			self.assertFalse(analysis.errors)


if __name__ == "__main__":
	unittest.main()
