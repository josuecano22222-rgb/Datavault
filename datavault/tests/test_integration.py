"""Frappe integration tests; these require a configured bench and site.

The import fallback is deliberately limited to Frappe itself.  An import error in
Datavault code must remain visible instead of being mistaken for a missing bench.
"""

import unittest

try:
	import frappe
except ImportError:
	frappe = None

if frappe is not None:
	from frappe.tests import IntegrationTestCase

	from datavault.api.entries import create_entry, get_entry, resolve_link, update_entry
	from datavault.api.exports import export_search_results
	from datavault.api.search import global_search
	from datavault.api.values import find_or_create_value, lookup_value
else:
	IntegrationTestCase = unittest.TestCase


@unittest.skipIf(frappe is None, "Frappe bench is not available")
class TestDatavaultIntegration(IntegrationTestCase):
	def setUp(self):
		self.suffix = frappe.generate_hash(length=6)

	def create(self, combination_type, values):
		return create_entry(data={"type": combination_type}, values=values)

	def test_specialized_value_is_reused(self):
		value = f"user-{self.suffix}@example.invalid"
		first = find_or_create_value("Email Datavault", value)
		second = find_or_create_value("Email Datavault", value)
		self.assertEqual(first["name"], second["name"])

	def test_entry_lifecycle_and_password_plaintext(self):
		username = f"user-{self.suffix}"
		password = f"synthetic-<{self.suffix}>"
		entry = self.create("USERNAME_PASSWORD", {"username": username, "password": password})
		self.assertIsNone(entry["url_name"])
		self.assertEqual(entry["password"], password)
		self.assertTrue(entry["password_name"])
		self.assertNotIn("password_protected", entry)
		loaded = get_entry(entry["name"])
		self.assertEqual(loaded["username"], username)
		self.assertEqual(loaded["password"], password)

	def test_password_lookup_returns_plaintext(self):
		value = f"synthetic-{self.suffix}"
		created = find_or_create_value("Password Datavault", value)
		self.assertEqual(created["value"], value)
		plaintext = lookup_value("Password Datavault", value, include_password=True)
		self.assertEqual(plaintext["value"], value)
		without_value = lookup_value("Password Datavault", value, return_value=False)
		self.assertNotIn("value", without_value)

	def test_opaque_password_name_is_not_a_raw_password(self):
		first = find_or_create_value("Password Datavault", f"first-{self.suffix}")
		raw_value = first["name"]
		second = find_or_create_value("Password Datavault", raw_value)
		self.assertEqual(second["value"], raw_value)
		self.assertNotEqual(second["name"], first["name"])

	def test_entry_raw_password_matching_opaque_name_creates_distinct_value(self):
		first = find_or_create_value("Password Datavault", f"first-{self.suffix}")
		raw_password = first["name"]
		entry = self.create(
			"USERNAME_PASSWORD",
			{
				"username": f"user-{self.suffix}",
				"password": raw_password,
			},
		)
		self.assertEqual(entry["password"], raw_password)
		self.assertNotEqual(entry["password_name"], first["name"])
		self.assertEqual(get_entry(entry["name"])["password"], raw_password)

	def test_entry_raw_non_password_name_collision_creates_distinct_value(self):
		created = find_or_create_value("Username Datavault", f"raw-user-{self.suffix}")
		legacy_name = f"legacy-name-{self.suffix}"
		frappe.rename_doc("Username Datavault", created["name"], legacy_name, force=True)
		entry = self.create(
			"USERNAME_PASSWORD",
			{"username": legacy_name, "password": f"synthetic-{self.suffix}"},
		)
		self.assertNotEqual(entry["username_name"], legacy_name)
		self.assertEqual(get_entry(entry["name"])["username"], legacy_name)

	def test_entry_explicit_link_mapping_selects_renamed_non_password_record(self):
		created = find_or_create_value("Username Datavault", f"raw-user-{self.suffix}")
		legacy_name = f"legacy-name-{self.suffix}"
		frappe.rename_doc("Username Datavault", created["name"], legacy_name, force=True)
		entry = create_entry(
			data={"type": "USERNAME_PASSWORD"},
			values={"password": f"synthetic-{self.suffix}"},
			links={"username": legacy_name},
		)
		self.assertEqual(entry["username_name"], legacy_name)
		self.assertEqual(get_entry(entry["name"])["username"], f"raw-user-{self.suffix}")

	def test_search_modes_and_invalid_query(self):
		email = f"user-{self.suffix}@example.invalid"
		self.create("EMAIL_PASSWORD", {"email_address": email, "password": f"synthetic-{self.suffix}"})
		exact = global_search(f"email:{email}", mode="exact")
		self.assertGreaterEqual(exact["total"], 1)
		prefix = global_search(f"email:user-{self.suffix}", mode="prefix")
		self.assertGreaterEqual(prefix["total"], 1)
		suffix = global_search("email:@example.invalid", mode="suffix")
		self.assertGreaterEqual(suffix["total"], 1)
		partial = global_search(self.suffix, mode="partial")
		self.assertGreaterEqual(partial["total"], 1)
		with self.assertRaises(frappe.ValidationError):
			global_search("email:foo AND", mode="partial")

	def test_type_change_clears_irrelevant_link(self):
		entry = self.create(
			"USERNAME_PASSWORD",
			{"username": f"user-{self.suffix}", "password": f"synthetic-{self.suffix}"},
		)
		updated = update_entry(
			entry["name"],
			data={"type": "EMAIL_PASSWORD"},
			values={"email_address": f"new-{self.suffix}@example.invalid"},
		)
		self.assertIsNone(updated["username"])
		self.assertEqual(updated["email_address"], f"new-{self.suffix}@example.invalid")

	def test_export_includes_original_password(self):
		password = f"synthetic-{self.suffix}"
		entry = self.create(
			"USERNAME_PASSWORD",
			{"username": f"user-{self.suffix}", "password": password},
		)
		exported = export_search_results(query=entry["name"], mode="exact")
		self.assertTrue(exported["password_included"])
		self.assertIn(password, exported["content"])

	def test_structured_filters_apply_to_search_and_export(self):
		password = f"synthetic-filter-{self.suffix}"
		username = f"filter-user-{self.suffix}"
		entry = self.create("USERNAME_PASSWORD", {"username": username, "password": password})
		filter_groups = {
			"match": "all",
			"conditions": [
				{"field": "username", "operator": "exact", "value": username},
				{"field": "password", "operator": "exact", "value": password},
			],
			"groups": [
				{
					"match": "any",
					"conditions": [{"field": "type", "operator": "exact", "value": "USERNAME_PASSWORD"}],
				}
			],
		}
		result = global_search(filter_groups=filter_groups)
		self.assertIn(entry["name"], [row["name"] for row in result["results"]])
		exported = export_search_results(
			filter_groups=filter_groups,
			columns=["name", "username", "password"],
		)
		self.assertIn(password, exported["content"])
		self.assertIn(entry["name"], exported["content"])

	def test_selected_export_preserves_original_password(self):
		password = f"synthetic-selected-{self.suffix}"
		entry = self.create(
			"USERNAME_PASSWORD",
			{"username": f"selected-user-{self.suffix}", "password": password},
		)
		exported = export_search_results(
			entry_names=[entry["name"]],
			columns=["name", "password"],
			file_format="csv",
		)
		self.assertEqual(exported["rows"], 1)
		self.assertIn(password, exported["content"])

	def test_resolve_link_returns_only_a_link_response(self):
		value = f"user-{self.suffix}"
		created = find_or_create_value("Username Datavault", value)
		entry = self.create(
			"USERNAME_PASSWORD",
			{"username": value, "password": f"synthetic-{self.suffix}"},
		)
		resolved = resolve_link("Username Datavault", link_name=created["name"], name=entry["name"])
		self.assertEqual(resolved["name"], created["name"])
		self.assertNotIn("value", resolved)
		self.assertNotIn("password", resolved)

	def test_resolve_existing_password_link_without_creating_a_value(self):
		password = f"synthetic-{self.suffix}"
		created = find_or_create_value("Password Datavault", password)
		entry = self.create(
			"USERNAME_PASSWORD",
			{"username": f"user-{self.suffix}", "password": password},
		)
		resolved = resolve_link("Password Datavault", link_name=created["name"], name=entry["name"])
		self.assertEqual(resolved["name"], created["name"])
		self.assertNotIn("value", resolved)


if __name__ == "__main__":
	unittest.main()
