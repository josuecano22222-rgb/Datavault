"""Integration tests for the Datavault Data Import provider.

These tests need a configured Frappe site. The standalone row-analysis tests
run without Frappe; these tests are skipped explicitly when no bench is present.
"""

import unittest

try:
	import frappe
except ImportError:
	frappe = None

if frappe is not None:
	from frappe.tests import IntegrationTestCase

	from datavault.import_provider import DatavaultEntryImportProvider
else:
	IntegrationTestCase = unittest.TestCase


@unittest.skipIf(frappe is None, "Frappe bench is not available")
class TestDatavaultImportProvider(IntegrationTestCase):
	def setUp(self):
		self.suffix = frappe.generate_hash(length=6)
		self.provider = DatavaultEntryImportProvider()

	def test_schema_maps_the_supplied_excel_headers(self):
		schema = self.provider.get_import_fields()
		labels = {field["label"] for field in schema["fields"]}
		self.assertTrue(
			{
				"Url Name",
				"Domain Name",
				"Email Address",
				"Username",
				"Phone",
				"Password",
				"Ipv4 OR Ipv6",
				"Unknown",
			}.issubset(labels)
		)
		type_field = next(field for field in schema["fields"] if field["fieldname"] == "type")
		self.assertEqual(type_field["fieldtype"], "Data")

	def test_padded_ip_header_maps_automatically_and_imports(self):
		from frappe.core.doctype.data_import.importer import get_df_for_column_header

		df = get_df_for_column_header("Datavault Entry", " Ipv4 OR Ipv6")
		self.assertIsNotNone(df)
		self.assertEqual(df.fieldname, " Ipv4 OR Ipv6")

		importer = frappe._dict(import_type="Insert New Records")
		entry, _ = self.provider.import_row(
			importer,
			{
				"Url Name": f"https://{self.suffix}.example.test/login",
				"Domain Name": f"{self.suffix}.example.test",
				"Email Address": f"user-{self.suffix}@example.test",
				"Password": f"secret-{self.suffix}",
				" Ipv4 OR Ipv6": "192.0.2.42",
			},
		)
		self.assertEqual(entry.type, "URL_DOMAIN_EMAIL_PASSWORD_IP")
		self.assertEqual(entry.ipv4_or_ipv6, "192.0.2.42")

	def test_import_row_infers_type_and_reuses_specialized_records(self):
		values = {
			"url_name": f"https://{self.suffix}.example.test/login",
			"domain_name": f"{self.suffix}.example.test",
			"email_address": f"user-{self.suffix}@example.test",
			"password": f"  synthetic-{self.suffix}  ",
		}
		importer = frappe._dict(import_type="Insert New Records")
		first, _ = self.provider.import_row(importer, values)
		second, _ = self.provider.import_row(importer, values)
		self.assertEqual(first.type, "URL_DOMAIN_EMAIL_PASSWORD")
		self.assertEqual(second.type, "URL_DOMAIN_EMAIL_PASSWORD")
		for fieldname in values:
			self.assertEqual(first.get(fieldname), second.get(fieldname))

	def test_import_row_ignores_frappe_unsaved_marker(self):
		importer = frappe._dict(import_type="Insert New Records")
		entry, _ = self.provider.import_row(
			importer,
			{
				"__unsaved": 1,
				"username": f"user-{self.suffix}",
				"password": f"secret-{self.suffix}",
			},
		)
		self.assertEqual(entry.type, "USERNAME_PASSWORD")

	def test_import_accepts_renamed_non_password_record_name(self):
		from datavault.api.entries import get_entry
		from datavault.api.values import find_or_create_value

		raw_username = f"raw-user-{self.suffix}"
		created = find_or_create_value("Username Datavault", raw_username)
		legacy_name = f"legacy-name-{self.suffix}"
		frappe.rename_doc("Username Datavault", created["name"], legacy_name, force=True)
		importer = frappe._dict(import_type="Insert New Records")
		entry, _ = self.provider.import_row(
			importer,
			{"username": legacy_name, "password": f"secret-{self.suffix}"},
		)
		# The original cell name is retained as the Entry Link. The specialized
		# record's authoritative value remains unchanged for raw API consumers.
		self.assertEqual(entry.username, legacy_name)
		self.assertEqual(frappe.get_doc("Username Datavault", entry.username).username, raw_username)
		self.assertEqual(get_entry(entry.name)["username"], raw_username)

	def test_import_does_not_treat_opaque_password_name_as_a_link(self):
		from datavault.api.entries import get_entry
		from datavault.api.values import find_or_create_value

		created = find_or_create_value("Password Datavault", f"first-{self.suffix}")
		opaque_name = created["name"]
		importer = frappe._dict(import_type="Insert New Records")
		entry, _ = self.provider.import_row(
			importer,
			{"username": f"user-{self.suffix}", "password": opaque_name},
		)
		self.assertNotEqual(entry.password, opaque_name)
		self.assertEqual(get_entry(entry.name)["password"], opaque_name)

	def test_incomplete_row_is_rejected_without_creating_an_entry(self):
		before = frappe.db.count("Datavault Entry")
		importer = frappe._dict(import_type="Insert New Records")
		with self.assertRaises(frappe.ValidationError):
			self.provider.import_row(
				importer,
				{
					"url_name": f"https://{self.suffix}.example.test",
					"domain_name": f"{self.suffix}.example.test",
					"email_address": f"user-{self.suffix}@example.test",
				},
			)
		self.assertEqual(frappe.db.count("Datavault Entry"), before)

	def test_update_requires_an_explicit_entry_id(self):
		importer = frappe._dict(import_type="Update Existing Records")
		with self.assertRaises(frappe.ValidationError):
			self.provider.import_row(
				importer,
				{"username": f"user-{self.suffix}", "password": f"secret-{self.suffix}"},
			)

	def test_update_rejects_generic_id_without_entry_id(self):
		importer = frappe._dict(import_type="Update Existing Records")
		with self.assertRaises(frappe.ValidationError):
			self.provider.import_row(
				importer,
				{
					"name": "DER-9999",
					"username": f"user-{self.suffix}",
					"password": f"secret-{self.suffix}",
				},
			)

	def test_insert_rejects_an_explicit_entry_id(self):
		importer = frappe._dict(import_type="Insert New Records")
		with self.assertRaises(frappe.ValidationError):
			self.provider.import_row(
				importer,
				{
					"entry_name": "DER-9999",
					"username": f"user-{self.suffix}",
					"password": f"secret-{self.suffix}",
				},
			)

	def test_preview_reports_missing_password_as_row_information(self):
		columns = []
		for index, (header, fieldname) in enumerate(
			(("Url Name", "url_name"), ("Domain Name", "domain_name"), ("Email Address", "email_address"))
		):
			columns.append(
				frappe._dict(
					index=index,
					header_title=header,
					df=frappe._dict(fieldname=fieldname),
					skip_import=False,
					map_to_field=None,
				)
			)
		row = frappe._dict(
			row_number=2,
			data=[
				f"https://{self.suffix}.example.test",
				f"{self.suffix}.example.test",
				f"user-{self.suffix}@example.test",
			],
		)
		import_file = frappe._dict(header=frappe._dict(columns=columns), data=[row])
		warnings = self.provider.validate(import_file)
		self.assertTrue(
			any(
				warning.get("row") == 2
				and warning.get("type") == "info"
				and "Password is required" in warning.get("message", "")
				for warning in warnings
			)
		)


if __name__ == "__main__":
	unittest.main()
