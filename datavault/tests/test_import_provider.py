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

	def run_import(self, import_type, **row):
		return self.provider.import_row(frappe._dict(import_type=import_type), row)

	def create(self, **values):
		return self.run_import("Insert New Records", **values)[0].name

	def values_of(self, name):
		from datavault.api.entries import get_entry

		entry = get_entry(name)
		return {
			field: entry[field]
			for field in ("url_name", "email_address", "username", "phone", "password", "unknown")
			if entry.get(field)
		}

	def test_update_with_an_id_changes_only_the_given_values(self):
		user, email = f"user-{self.suffix}", f"{self.suffix}@example.test"
		for column in ("entry_name", "name"):
			with self.subTest(column=column):
				name = self.create(username=user, email_address=email, password=f"old-{column}-{self.suffix}")
				entry, action = self.run_import(
					"Update Existing Records", **{column: name}, password=f"new-{column}-{self.suffix}"
				)
				self.assertEqual((entry.name, action), (name, "Update"))
				self.assertEqual(entry.type, "EMAIL_USERNAME_PASSWORD")
				self.assertEqual(
					self.values_of(name),
					{"username": user, "email_address": email, "password": f"new-{column}-{self.suffix}"},
				)

	def test_update_finds_the_entry_by_any_identifying_value(self):
		values = {"email_address": f"{self.suffix}@example.test", "phone": f"+31{self.suffix}"}
		name = self.create(**values, password=f"old-{self.suffix}")
		for number, given in enumerate(
			({"email_address": values["email_address"].upper()}, {"phone": values["phone"]}, values)
		):
			with self.subTest(given=sorted(given)):
				password = f"new-{number}-{self.suffix}"
				entry, _ = self.run_import("Update Existing Records", **given, password=password)
				self.assertEqual(entry.name, name)
				self.assertEqual(self.values_of(name), {**values, "password": password})

	def test_update_by_id_can_add_a_field_and_a_type_can_remove_one(self):
		name = self.create(username=f"user-{self.suffix}", password=f"secret-{self.suffix}")
		entry, _ = self.run_import("Update Existing Records", entry_name=name, phone=f"+31{self.suffix}")
		self.assertEqual(entry.type, "USERNAME_PHONE_PASSWORD")
		entry, _ = self.run_import("Update Existing Records", entry_name=name, type="PHONE_PASSWORD")
		self.assertEqual(entry.type, "PHONE_PASSWORD")
		self.assertFalse(entry.username)

	def test_update_refuses_to_guess(self):
		user = f"user-{self.suffix}"
		first = self.create(username=user, password=f"one-{self.suffix}")
		second = self.create(username=user, password=f"two-{self.suffix}")
		cases = {
			"several": {"username": user, "password": f"three-{self.suffix}"},
			"none": {"username": f"other-{self.suffix}", "password": "x"},
			"unknown ID": {"entry_name": f"DER-{self.suffix}", "username": user, "password": "x"},
			"only a password": {"password": f"one-{self.suffix}"},
			"nothing stored has both": {"username": user, "phone": "+3100", "password": "x"},
		}
		for case, row in cases.items():
			with self.subTest(case=case), self.assertRaises(frappe.ValidationError) as error:
				self.run_import("Update Existing Records", **row)
			if case == "several":
				self.assertIn(first, str(error.exception))
				self.assertIn(second, str(error.exception))
		self.assertEqual(self.values_of(first)["password"], f"one-{self.suffix}")
		self.assertEqual(self.values_of(second)["password"], f"two-{self.suffix}")

		# The stored password tells which of the two the row is about.
		entry, _ = self.run_import(
			"Update Existing Records",
			username=user,
			password=f"two-{self.suffix}",
			unknown=f"n-{self.suffix}",
		)
		self.assertEqual(entry.name, second)

	def test_upsert_without_an_id_updates_the_same_entry_or_inserts(self):
		row = {"email_address": f"{self.suffix}@example.test", "username": f"user-{self.suffix}"}
		both, action = self.run_import("Insert or Update Records", **row, password=f"one-{self.suffix}")
		self.assertEqual(action, "Insert")
		again, action = self.run_import("Insert or Update Records", **row, password=f"two-{self.suffix}")
		self.assertEqual((again.name, action), (both.name, "Update"))

		# A complete row with fewer fields is another Entry; it must not overwrite this one.
		other, action = self.run_import(
			"Insert or Update Records", email_address=row["email_address"], password=f"three-{self.suffix}"
		)
		self.assertEqual(action, "Insert")
		self.assertNotEqual(other.name, both.name)
		self.assertEqual(self.values_of(both.name)["password"], f"two-{self.suffix}")

		# An incomplete row cannot be a new Entry, so it belongs to the one it matches.
		entry, action = self.run_import(
			"Insert or Update Records", username=row["username"], unknown=f"note-{self.suffix}"
		)
		self.assertEqual((entry.name, action), (both.name, "Update"))

	def test_insert_ignores_an_unused_id_and_refuses_an_existing_one(self):
		row = {"username": f"user-{self.suffix}", "password": f"secret-{self.suffix}"}
		entry, _ = self.run_import("Insert New Records", entry_name=f"DER-{self.suffix}", **row)
		self.assertNotEqual(entry.name, f"DER-{self.suffix}")
		before = frappe.db.count("Datavault Entry")
		with self.assertRaises(frappe.ValidationError):
			self.run_import("Insert New Records", entry_name=entry.name, **row)
		self.assertEqual(frappe.db.count("Datavault Entry"), before)

	def test_update_respects_entry_permissions(self):
		values = {"username": f"user-{self.suffix}"}
		name = self.create(**values, password=f"secret-{self.suffix}")
		with self.set_user("Guest"), self.assertRaises(frappe.PermissionError):
			self.run_import("Update Existing Records", **values, password=f"stolen-{self.suffix}")
		self.assertEqual(self.values_of(name)["password"], f"secret-{self.suffix}")

	def test_update_through_data_import(self):
		"""Run Frappe's own importer on a file, as the Data Import page does."""

		import tempfile

		from datavault.import_provider import import_datavault_file

		email = f"{self.suffix}@example.test"
		name = self.create(email_address=email, password=f"old-{self.suffix}")
		for header, key in (("ID", name), ("Entry ID", name), ("Email Address", email)):
			with self.subTest(header=header), tempfile.NamedTemporaryFile("w", suffix=".csv") as file:
				password = f"{header}-{self.suffix}"
				file.write(f"{header},Password\n{key},{password}\n")
				file.flush()
				import_datavault_file(file.name, "update")
				self.assertEqual(self.values_of(name), {"email_address": email, "password": password})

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
