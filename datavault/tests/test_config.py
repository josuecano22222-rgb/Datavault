import json
import unittest
from pathlib import Path

from datavault.datavault_config import (
	TYPE_FIELDS,
	VALUE_FIELDS,
	DatavaultValidationError,
	get_irrelevant_fields,
	get_required_fields,
	get_visible_fields,
	normalize_value,
	public_value_metadata,
	validate_combination,
)


class ConfigTests(unittest.TestCase):
	def test_all_existing_combination_types_are_preserved(self):
		expected = {
			"USERNAME_PASSWORD",
			"EMAIL_PASSWORD",
			"PHONE_PASSWORD",
			"URL_EMAIL_PASSWORD",
			"URL_USERNAME_PASSWORD",
			"URL_PHONE_PASSWORD",
			"DOMAIN_EMAIL_PASSWORD",
			"DOMAIN_USERNAME_PASSWORD",
			"DOMAIN_PHONE_PASSWORD",
			"EMAIL_PASSWORD_IP",
			"USERNAME_PASSWORD_IP",
			"PHONE_PASSWORD_IP",
			"URL_DOMAIN_EMAIL_PASSWORD",
			"URL_DOMAIN_USERNAME_PASSWORD",
			"URL_DOMAIN_PHONE_PASSWORD",
			"URL_EMAIL_PASSWORD_IP",
			"URL_USERNAME_PASSWORD_IP",
			"URL_PHONE_PASSWORD_IP",
			"DOMAIN_EMAIL_PASSWORD_IP",
			"DOMAIN_USERNAME_PASSWORD_IP",
			"DOMAIN_PHONE_PASSWORD_IP",
			"URL_DOMAIN_EMAIL_PASSWORD_IP",
			"URL_DOMAIN_USERNAME_PASSWORD_IP",
			"URL_DOMAIN_PHONE_PASSWORD_IP",
		}
		self.assertTrue(expected.issubset(TYPE_FIELDS))
		self.assertEqual(len(TYPE_FIELDS), 56)

	def test_docType_options_match_the_authoritative_mapping(self):
		path = (
			Path(__file__).resolve().parents[1]
			/ "datavault"
			/ "doctype"
			/ "datavault_entry"
			/ "datavault_entry.json"
		)
		metadata = json.loads(path.read_text())
		type_field = next(field for field in metadata["fields"] if field.get("fieldname") == "type")
		options = [option for option in type_field["options"].splitlines() if option]
		self.assertEqual(options, list(TYPE_FIELDS))
		self.assertEqual(len(options), 56)

	def test_every_type_has_required_fields_and_optional_unknown(self):
		for combination_type, required in TYPE_FIELDS.items():
			with self.subTest(combination_type=combination_type):
				self.assertEqual(get_required_fields(combination_type), required)
				self.assertIn("unknown", get_visible_fields(combination_type))
				self.assertTrue(set(required).issubset(get_visible_fields(combination_type)))
				self.assertFalse(set(get_irrelevant_fields(combination_type)) & set(required))

	def test_validation_clears_irrelevant_values(self):
		values = validate_combination(
			"USERNAME_PASSWORD",
			{"username": " admin ", "password": "secret", "url_name": "stale"},
			clear_irrelevant=True,
		)
		self.assertEqual(values["username"], "admin")
		self.assertNotIn("url_name", values)

	def test_required_and_invalid_values_are_rejected(self):
		with self.assertRaises(DatavaultValidationError):
			validate_combination("EMAIL_PASSWORD", {"email_address": "a@example.invalid"})
		with self.assertRaises(DatavaultValidationError):
			validate_combination(
				"PHONE_PASSWORD_IP", {"phone": "1", "password": "x", "ipv4_or_ipv6": "not-an-ip"}
			)

	def test_password_length_error_does_not_echo_secret(self):
		secret = "x" * 141
		with self.assertRaises(DatavaultValidationError) as raised:
			normalize_value("password", secret)
		self.assertNotIn(secret, str(raised.exception))

	def test_authoritative_field_names_are_unchanged(self):
		self.assertEqual(VALUE_FIELDS["ipv4_or_ipv6"][1], "ipv4_or_ipv6")
		self.assertEqual(VALUE_FIELDS["email_address"][1], "email_address")

	def test_password_metadata_has_no_protected_restriction(self):
		metadata = {field["fieldname"]: field for field in public_value_metadata()}
		self.assertNotIn("protected", metadata["password"])
		self.assertEqual(normalize_value("password", "  plain-text  "), "  plain-text  ")
		self.assertEqual(normalize_value("password", "synthetic-<value>"), "synthetic-<value>")
		self.assertEqual(normalize_value("password", "   "), "")

	def test_password_field_bypasses_html_sanitization_without_changing_permissions(self):
		path = (
			Path(__file__).resolve().parents[1]
			/ "datavault"
			/ "doctype"
			/ "password_datavault"
			/ "password_datavault.json"
		)
		metadata = json.loads(path.read_text())
		field = next(field for field in metadata["fields"] if field["fieldname"] == "password")
		self.assertEqual(field["ignore_xss_filter"], 1)
		self.assertEqual(metadata["permissions"][0]["role"], "System Manager")
		self.assertTrue(metadata["permissions"][0]["read"])

	def test_standard_exports_and_password_fields_remain_enabled(self):
		base = Path(__file__).resolve().parents[1] / "datavault" / "doctype"
		for doctype in ("datavault_entry", "password_datavault"):
			metadata = json.loads((base / doctype / f"{doctype}.json").read_text())
			self.assertEqual(metadata["permissions"][0]["export"], 1)
		password = json.loads((base / "password_datavault" / "password_datavault.json").read_text())
		field = password["fields"][0]
		for flag in ("in_filter", "in_global_search", "in_list_view", "in_preview", "in_standard_filter"):
			self.assertEqual(field[flag], 1)


if __name__ == "__main__":
	unittest.main()
