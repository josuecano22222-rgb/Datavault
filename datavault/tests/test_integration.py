"""Frappe integration tests; these require a configured bench and site.

The import fallback is deliberately limited to Frappe itself.  An import error in
Datavault code must remain visible instead of being mistaken for a missing bench.
"""

import unittest
from unittest.mock import patch

try:
	import frappe
except ImportError:
	frappe = None

if frappe is not None:
	from frappe.tests import IntegrationTestCase

	from datavault.api.bulk import bulk_create_entries, retry_failed_entries
	from datavault.api.entries import create_entry, get_entry, resolve_link, update_entry, validate_entry
	from datavault.api.exports import export_search_results
	from datavault.api.search import exact_search, get_result_count, global_search
	from datavault.api.values import find_or_create_value, lookup_value
else:
	IntegrationTestCase = unittest.TestCase


@unittest.skipIf(frappe is None, "Frappe bench is not available")
class TestDatavaultIntegration(IntegrationTestCase):
	def setUp(self):
		self.suffix = frappe.generate_hash(length=12)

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

	def test_search_indexes_exist_and_survive_a_schema_sync(self):
		from datavault.search.indexes import ensure_search_indexes

		report = ensure_search_indexes()
		self.assertEqual(report["created"], [], "installation should have created every index")
		self.assertIn("datavault_entry_password_name_idx", report["already_present"])
		self.assertEqual(report["partial_search_indexed"], frappe.db.db_type == "postgres")
		for doctype in ("Datavault Entry", "Password Datavault", "Email Datavault"):
			frappe.db.updatedb(doctype)
		self.assertEqual(ensure_search_indexes()["created"], [])

	def test_negated_and_combined_searches_keep_entries_without_the_field(self):
		values = {"username": f"user-{self.suffix}", "password": f"secret-{self.suffix}"}
		without_email = self.create("USERNAME_PASSWORD", values)["name"]
		with_email = self.create(
			"EMAIL_USERNAME_PASSWORD", {**values, "email_address": f"Mail-{self.suffix}@example.invalid"}
		)["name"]
		cases = {
			self.suffix: {without_email, with_email},
			f"mail-{self.suffix}": {with_email},
			f"username:{self.suffix} AND NOT email:{self.suffix}": {without_email},
			f"username:{self.suffix} AND NOT (email:{self.suffix} OR phone:{self.suffix})": {without_email},
			f"{without_email} AND username:{self.suffix}": {without_email},
			f"email:{self.suffix} AND NOT password:{self.suffix}": set(),
		}
		for query, expected in cases.items():
			for limit in (1000, 0):
				# The result must not depend on how the names are looked up.
				with self.subTest(query=query, limit=limit):
					with patch("datavault.search.engine._MAX_LISTED_NAMES", limit):
						result = global_search(query, mode="boolean", exact_total=False)
					self.assertEqual({row["name"] for row in result["results"]}, expected)
					self.assertEqual((result["total"], result["total_is_exact"]), (len(expected), True))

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

	def test_search_wrappers_tolerate_frappe_request_metadata(self):
		username = f"wrapper-{self.suffix}"
		self.create("USERNAME_PASSWORD", {"username": username, "password": f"synthetic-{self.suffix}"})
		for method in (exact_search, get_result_count):
			with self.subTest(method=method.__name__):
				# Frappe's HTTP handler passes the whole form dictionary, with cmd.
				result = frappe.call(method, query=f"username:{username}", cmd="ignored")
				self.assertEqual(result["total"], 1)

	def test_methods_that_receive_values_accept_only_post(self):
		methods = (
			exact_search,
			export_search_results,
			get_result_count,
			global_search,
			lookup_value,
			validate_entry,
			bulk_create_entries,
			create_entry,
			find_or_create_value,
			resolve_link,
			retry_failed_entries,
			update_entry,
		)
		for method in methods:
			with self.subTest(method=method.__name__):
				allowed = frappe.allowed_http_methods_for_whitelisted_func[method]
				self.assertEqual(tuple(allowed), ("POST",))

	def test_limited_export_has_no_repeated_or_missing_rows(self):
		prefix = f"page-{self.suffix}"
		for index in range(205):
			self.create(
				"USERNAME_PASSWORD",
				{"username": f"{prefix}-{index}", "password": f"synthetic-{self.suffix}"},
			)
		options = {"query": f"username:{prefix}", "columns": ["name"], "file_format": "json"}
		complete = frappe.parse_json(export_search_results(**options)["content"])
		limited = export_search_results(max_rows=203, **options)
		self.assertEqual(len(complete), 205)
		self.assertEqual(frappe.parse_json(limited["content"]), complete[:203])
		self.assertTrue(limited["truncated"])

	def test_search_export_is_logged_without_the_query(self):
		query = f"confidential-{self.suffix}"
		export_search_results(query=query)
		log = frappe.get_last_doc("Access Log", filters={"export_from": "Datavault Entry"})
		self.assertEqual(log.user, frappe.session.user)
		self.assertNotIn(query, log.as_json())

	def test_native_report_export_keeps_html_like_values(self):
		from datavault.native_report_export import _export_query

		password = f"a<b>{self.suffix}</b>_*"
		entry = self.create("USERNAME_PASSWORD", {"username": f"html-{self.suffix}", "password": password})
		form = {
			"doctype": "Datavault Entry",
			"fields": ["name", "password"],
			"filters": [["name", "=", entry["name"]]],
			"file_format_type": "Excel",
			"as_list": True,
		}
		_title, extension, content = _export_query(form, {}, populate_response=False)
		self.assertEqual(extension, "xlsx")

		from frappe.utils.xlsxutils import read_xlsx_file_from_attached_file

		rows = read_xlsx_file_from_attached_file(fcontent=content)
		self.assertIn(password, rows[1])

	def test_legacy_data_export_keeps_every_value(self):
		from frappe.utils.xlsxutils import read_xlsx_file_from_attached_file

		from datavault.import_utils import read_csv_rows
		from datavault.legacy_export import export_data

		passwords = {}
		for index, start in enumerate(("=x", "'=x", " a<b>c</b> ", 'q",')):
			password = f"{start}{self.suffix}"
			values = {"username": f"legacy-{index}-{self.suffix}", "password": password}
			passwords[self.create("USERNAME_PASSWORD", values)["name"]] = password
		readers = {
			"CSV": lambda: read_csv_rows(frappe.response["result"]),
			"Excel": lambda: read_xlsx_file_from_attached_file(fcontent=frappe.response["filecontent"]),
		}
		for file_type, read in readers.items():
			for template in (True, False):
				with self.subTest(file_type=file_type, template=template):
					export_data(
						doctype="Datavault Entry",
						all_doctypes=False,
						with_data=True,
						select_columns=frappe.as_json({"Datavault Entry": ["name", "password"]}),
						file_type=file_type,
						template=template,
						filters=frappe.as_json({"name": ["in", list(passwords)]}),
					)
					rows = [row for row in read() if any(cell in passwords for cell in row)]
					self.assertEqual({row[1]: row[2] for row in rows}, passwords)

	def test_data_import_document_keeps_every_value(self):
		from frappe.utils.file_manager import save_file

		from datavault.export_utils import csv_content

		# The importer commits every row, so this test removes what it created.
		passwords = {
			f"import-{index}-{self.suffix}": f"{start}{self.suffix}"
			for index, start in enumerate(("=x", "'=x", " a", "a<b>c</b>"))
		}
		rows = [{"username": username, "password": password} for username, password in passwords.items()]
		content = csv_content(
			rows, ["username", "password"], {"username": "Username", "password": "Password"}
		)
		file = save_file(f"datavault-{self.suffix}.csv", content.encode(), None, None, is_private=1)
		data_import = frappe.new_doc("Data Import")
		data_import.update(
			{
				"reference_doctype": "Datavault Entry",
				"import_type": "Insert New Records",
				"import_file": file.file_url,
			}
		)
		data_import.insert()
		names = []
		try:
			data_import.get_importer().import_data()
			for username, password in passwords.items():
				name = frappe.db.get_value(
					"Datavault Entry", {"username": lookup_value("Username Datavault", username)["name"]}
				)
				names.append(name)
				self.assertEqual(get_entry(name)["password"], password)
		finally:
			for name in names:
				frappe.delete_doc("Datavault Entry", name, force=True)
			for doctype, field, values in (
				("Username Datavault", "username", list(passwords)),
				("Password Datavault", "password", list(passwords.values())),
			):
				for name in frappe.get_all(doctype, {field: ["in", values]}, pluck="name"):
					frappe.delete_doc(doctype, name, force=True)
			frappe.delete_doc("Data Import", data_import.name, force=True)
			frappe.delete_doc("File", file.name, force=True)
			frappe.db.commit()  # nosemgrep

	def test_password_variant_never_links_another_password(self):
		password = f"synthetic-{self.suffix}"
		self.create("USERNAME_PASSWORD", {"username": f"first-{self.suffix}", "password": password})
		for index, variant in enumerate((password.upper(), f"{password} ")):
			values = {"username": f"variant-{index}-{self.suffix}", "password": variant}
			with self.subTest(variant=repr(variant)):
				if frappe.db.db_type == "mariadb":
					# Its collation cannot store both, so the Entry must be refused.
					self.assertIsNone(lookup_value("Password Datavault", variant))
					with self.assertRaises(frappe.ValidationError):
						self.create("USERNAME_PASSWORD", values)
				else:
					entry = self.create("USERNAME_PASSWORD", values)
					self.assertEqual(get_entry(entry["name"])["password"], variant)

	def test_link_suggestions_escape_stored_html(self):
		password = f"<img src=x onerror=alert(1)>{self.suffix}"
		created = find_or_create_value("Password Datavault", password)
		# Looked up as Frappe's request handler does, so the hook is covered as well.
		method = frappe.get_attr(frappe.override_whitelisted_method("frappe.desk.search.search_link"))
		self.assertTrue(method.__module__.startswith("datavault."))
		rows = frappe.call(method, doctype="Password Datavault", txt=self.suffix, cmd="ignored")
		self.assertEqual([row["value"] for row in rows], [created["name"]])
		self.assertIn(self.suffix, rows[0]["description"])
		self.assertNotIn("<img", rows[0]["description"])

	def test_background_bulk_job_runs_and_carries_no_plaintext(self):
		import inspect

		from datavault.api.bulk import get_bulk_status

		secret = f"synthetic-{self.suffix}"
		username = f"queued-{self.suffix}"
		entries = [
			{"type": "USERNAME_PASSWORD", "username": username, "password": secret},
			{"type": "USERNAME_PASSWORD", "username": f"incomplete-{self.suffix}"},
		]
		options = inspect.signature(frappe.enqueue).parameters
		with patch.object(frappe, "enqueue") as enqueue:
			job_id = bulk_create_entries(entries, background=True)["job_id"]
		(method,), queued = enqueue.call_args
		self.assertNotIn(secret, str(queued))
		self.assertNotIn(username, str(queued))

		# Frappe keeps its own options and passes only the rest to the method.
		arguments = {key: value for key, value in queued.items() if key not in options}
		with patch.object(frappe.db, "commit"):
			frappe.get_attr(method)(**arguments)
		status = get_bulk_status(job_id)
		self.assertEqual((status["state"], status["processed"]), ("completed_with_errors", 2))
		self.assertEqual([failure["index"] for failure in status["failures"]], [1])
		self.assertEqual(global_search(f"username:{username}")["total"], 1)

	def test_user_without_roles_cannot_read_or_probe_values(self):
		username = f"private-{self.suffix}"
		entry = self.create(
			"USERNAME_PASSWORD", {"username": username, "password": f"synthetic-{self.suffix}"}
		)
		user = frappe.get_doc(
			{
				"doctype": "User",
				"email": f"reader-{self.suffix}@example.com",
				"first_name": "Reader",
				"send_welcome_email": 0,
			}
		).insert()
		calls = {
			"get_entry": lambda: get_entry(entry["name"]),
			"global_search": lambda: global_search(username),
			"get_result_count": lambda: get_result_count(username),
			"export_search_results": lambda: export_search_results(query=username),
			"lookup_value": lambda: lookup_value("Username Datavault", username),
			"validate_entry": lambda: validate_entry(
				data={"type": "USERNAME_PASSWORD"},
				values={"username": username, "password": "guess"},
			),
		}
		with self.set_user(user.name):
			for name, call in calls.items():
				with self.subTest(name=name), self.assertRaises(frappe.PermissionError):
					call()


if __name__ == "__main__":
	unittest.main()
