import unittest

from datavault.datavault_config import TYPE_FIELDS, VALUE_FIELDS
from datavault.import_utils import analyze_import_row, canonical_header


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

	def test_empty_row_has_a_safe_error(self):
		analysis = analyze_import_row({})
		self.assertIsNone(analysis.combination_type)
		self.assertIn("At least one value is required to determine the Datavault type", analysis.errors)

	def test_entry_id_is_available_for_update_imports(self):
		analysis = analyze_import_row(
			{"Entry ID": "DER-0001", "Username": "alice", "Password": "secret"}
		)
		self.assertEqual(analysis.entry_name, "DER-0001")
		self.assertEqual(analysis.combination_type, "USERNAME_PASSWORD")

	def test_all_value_fields_have_an_import_header(self):
		self.assertEqual(set(VALUE_FIELDS), {canonical_header(label) for label in (
			"Url Name", "Domain Name", "Email Address", "Username", "Phone", "Password", "Ipv4 OR Ipv6", "Unknown"
		)})


if __name__ == "__main__":
	unittest.main()
