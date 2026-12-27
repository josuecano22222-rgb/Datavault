"""The same expectations for MariaDB and PostgreSQL; these require a bench site.

Every expected result is written here or computed in Python, never taken from the
database. Passing on both therefore means that both give the same answer. The few
intended differences are in ``TestDocumentedDifferences`` and ``docs/DATABASES.md``.
"""

import json
import random
import threading
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

try:
	import frappe
except ImportError:
	frappe = None

if frappe is not None:
	from frappe.tests import IntegrationTestCase

	from datavault.api.entries import create_entry, get_entry, update_entry
	from datavault.api.search import explain_search, global_search
	from datavault.api.values import find_or_create_value, lookup_value
	from datavault.database import is_postgres, query_plan, table_name
	from datavault.datavault_config import PRIMARY_DOCTYPE, VALUE_FIELDS
	from datavault.search.indexes import ensure_search_indexes
else:
	IntegrationTestCase = unittest.TestCase

LABELS = {"username": "username", "password": "password", "email_address": "email", "url_name": "url"}


class _DatabaseTestCase(IntegrationTestCase):
	def setUp(self):
		self.suffix = frappe.generate_hash(length=8)

	def create(self, **values):
		combination = {"email_address": "EMAIL_PASSWORD", "url_name": "URL_USERNAME_PASSWORD"}
		kind = next((combination[field] for field in combination if field in values), "USERNAME_PASSWORD")
		return create_entry(data={"type": kind}, values=values)

	def names(self, *args, **kwargs):
		"""Every name the search returns, paged the way a caller pages it.

		`total` counts the whole site, not this test's rows, and another test class may have left
		more than one page of matches behind, so a single page cannot stand for the result set.
		"""
		names, total = set(), None
		for page in range(1, 21):
			result = global_search(*args, page=page, page_size=200, **kwargs)
			total = result["total"]
			names.update(row["name"] for row in result["results"])
			if page * 200 >= total or not result["results"]:
				# The count the API reports is the number of rows a caller can actually reach.
				self.assertEqual(len(names), total)
				return names
		self.fail(f"the search reports {total} rows, more than this helper walks")


@unittest.skipIf(frappe is None, "Frappe bench is not available")
class TestStoredValues(_DatabaseTestCase):
	def test_text_is_stored_exactly(self):
		for text in (
			"مرحبا بالعالم ١٢٣",
			"كلمة\u200fسر",  # right-to-left mark
			"日本語 😀 👩‍👩‍👧",
			"e\u0301 is not é",  # decomposed and composed
			"  leading and trailing  ",
			"tab\tand \\ backslash \\\\ %s %(x)s 100% _",
			"quote ' double \" back ` semi ; -- /* */ $1 :name",
			"{'json': [1, null, true]}",
			"1.10",
			"007",
			"NULL",
			"true",
			"<b>&amp;</b>",
		):
			with self.subTest(text=text):
				password = f"{text}{self.suffix}{text}"
				entry = self.create(username=f"user-{frappe.generate_hash(length=8)}", password=password)
				self.assertEqual(get_entry(entry["name"])["password"], password)
				self.assertEqual(lookup_value("password", password)["value"], password)
				self.assertEqual(
					frappe.db.get_value("Password Datavault", entry["password_name"], "password"), password
				)

	def test_longest_value_counts_characters_not_bytes(self):
		value = self.suffix + "😀" * (140 - len(self.suffix))
		self.assertEqual(find_or_create_value("Password Datavault", value)["value"], value)
		with self.assertRaises(frappe.ValidationError):
			find_or_create_value("Password Datavault", value + "x")

	def test_text_that_one_database_cannot_store_is_refused_by_both(self):
		for text in ("nul\x00", "half pair \ud800"):
			for fieldname in ("password", "username"):
				with self.subTest(text=repr(text), fieldname=fieldname):
					with self.assertRaises(frappe.ValidationError):
						find_or_create_value(fieldname, text + self.suffix)
			with self.subTest(text=repr(text), search=True):
				with self.assertRaises(frappe.ValidationError):
					global_search(text)
				condition = {"field": "username", "operator": "contains", "value": text}
				with self.assertRaises(frappe.ValidationError):
					global_search(filter_groups={"conditions": [condition]})
		# The transaction is still usable.
		self.assertEqual(global_search(self.suffix)["total"], 0)

	def test_missing_values_are_null_and_searchable_as_empty(self):
		entry = self.create(username=f"user-{self.suffix}", password=f"secret-{self.suffix}")
		stored = frappe.db.get_value(PRIMARY_DOCTYPE, entry["name"], ["url_name", "email_address"])
		self.assertEqual(set(stored), {None})
		only = {"field": "name", "operator": "exact", "value": entry["name"]}
		for operator, expected in (("is_empty", {entry["name"]}), ("is_not_empty", set())):
			groups = {"conditions": [only, {"field": "url", "operator": operator}]}
			self.assertEqual(self.names(filter_groups=groups), expected)

	def test_addresses_differing_only_by_case_are_one_record(self):
		number = int(self.suffix, 36) % 65536 if self.suffix.isalnum() else 1
		for doctype, first, second in (
			("Email Datavault", f"User-{self.suffix}@Example.test", f"user-{self.suffix}@example.TEST"),
			("Domain Datavault", f"Dv-{self.suffix}.Example.test", f"dv-{self.suffix}.example.test"),
			("IP Datavault", f"FE80::ABCD:{number:X}", f"fe80::abcd:{number:x}"),
		):
			with self.subTest(doctype=doctype):
				created = find_or_create_value(doctype, first)
				self.assertEqual(find_or_create_value(doctype, second)["name"], created["name"])
				self.assertEqual(lookup_value(doctype, second)["name"], created["name"])
				value_field = next(c[1] for c in VALUE_FIELDS.values() if c[0] == doctype)
				with self.assertRaises(frappe.DuplicateEntryError):
					frappe.get_doc({"doctype": doctype, value_field: second}).insert()

	def test_modified_time_keeps_microseconds(self):
		entry = self.create(username=f"user-{self.suffix}", password=f"secret-{self.suffix}")
		moment = datetime(2024, 2, 29, 23, 59, 59, 123456)
		frappe.db.set_value(
			PRIMARY_DOCTYPE, entry["name"], {"creation": moment, "modified": moment}, update_modified=False
		)
		stored = frappe.db.get_value(PRIMARY_DOCTYPE, entry["name"], ["creation", "modified"])
		self.assertEqual(tuple(stored), (moment, moment))


@unittest.skipIf(frappe is None, "Frappe bench is not available")
class TestSearchEquivalence(_DatabaseTestCase):
	"""Compare the SQL with a straightforward implementation in Python."""

	WORDS = ("Alpha", "beta", "GAMMA", "a_b", "50%", "back\\slash", "مرحبا", "数据", "x'y", "0012", "12.50")

	def setUp(self):
		super().setUp()
		self.random = random.Random(20260101)
		self.entries = {}
		for index in range(40):

			def text(number=index):
				return f"{self.random.choice(self.WORDS)}-{self.suffix}-{number}-{self.random.choice(self.WORDS)}"

			values = {"username": text(), "password": text()}
			if index % 3 == 0:
				values = {"email_address": f"U{index}.{self.suffix}@Mail{index % 4}.test", "password": text()}
			elif index % 3 == 1:
				values["url_name"] = f"https://Host{index % 5}.test/{self.suffix}/{index}_a%20b"
			self.entries[self.create(**values)["name"]] = values

	def matches(self, values, fieldname, text, mode):
		stored = values.get(fieldname)
		if stored is None:
			return False
		stored, text = stored.lower(), text.lower()
		return {
			"exact": stored == text,
			"prefix": stored.startswith(text),
			"suffix": stored.endswith(text),
			"partial": text in stored,
		}[mode]

	def found(self, query, mode="partial", **kwargs):
		return self.names(query, mode=mode, **kwargs) & set(self.entries)

	def random_text(self):
		values = self.random.choice(list(self.entries.values()))
		stored = self.random.choice(list(values.values()))
		start = self.random.randrange(len(stored) - 3)
		text = stored[start : start + self.random.choice((3, 5, 9, 200))]
		return self.random.choice((text, text.upper(), text.lower()))

	@staticmethod
	def quoted(text):
		return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'

	def test_single_terms_in_every_mode(self):
		checked = 0
		for _attempt in range(120):
			text = self.random_text()
			if text != text.strip():
				continue
			fieldname = self.random.choice(list(LABELS))
			mode = self.random.choice(("exact", "prefix", "suffix", "partial"))
			with self.subTest(text=text, fieldname=fieldname, mode=mode):
				expected = {
					name
					for name, values in self.entries.items()
					if self.matches(values, fieldname, text, mode)
				}
				self.assertEqual(self.found(f"{LABELS[fieldname]}:{self.quoted(text)}", mode), expected)
				checked += len(expected)
		# Without matches the comparison would prove nothing.
		self.assertGreater(checked, 50)

	def test_combined_terms(self):
		for _attempt in range(60):
			first, second = (self.random_text().strip() for _side in range(2))
			left, right = self.random.choice(list(LABELS)), self.random.choice(list(LABELS))
			operator = self.random.choice(("AND", "OR", "AND NOT"))
			terms = f"{LABELS[left]}:{self.quoted(first)} {operator} {LABELS[right]}:{self.quoted(second)}"
			with self.subTest(terms=terms):
				expected = set()
				for name, values in self.entries.items():
					a = self.matches(values, left, first, "partial")
					b = self.matches(values, right, second, "partial")
					if {"AND": a and b, "OR": a or b, "AND NOT": a and not b}[operator]:
						expected.add(name)
				self.assertEqual(self.found(f"({terms}) AND {self.suffix}"), expected)

	def test_wildcards_and_escapes_are_plain_text(self):
		for text in ("a_b", "50%", "back\\slash", "x'y"):
			with self.subTest(text=text):
				expected = {
					name
					for name, values in self.entries.items()
					if self.matches(values, "password", text, "partial")
				}
				self.assertEqual(self.found(f"password:{self.quoted(text)}"), expected)

	def test_pages_are_complete_and_ordered(self):
		for direction in ("asc", "desc"):
			sort, seen = [{"field": "creation", "direction": direction}], []
			for page in range(1, 6):
				rows = global_search(self.suffix, page=page, page_size=10, sort=sort)["results"]
				seen += [(row["creation"], row["name"]) for row in rows]
			self.assertEqual({name for _creation, name in seen}, set(self.entries))
			self.assertEqual(len(seen), len(self.entries))
			moments = [creation for creation, _name in seen]
			self.assertEqual(moments, sorted(moments, reverse=direction == "desc"))

	def test_huge_page_number_is_an_empty_page(self):
		self.assertEqual(global_search(self.suffix, page=10**30)["results"], [])

	def test_date_filters_agree(self):
		names = sorted(self.entries)[:4]
		start = datetime(2024, 3, 10)
		moments = [
			start - timedelta(microseconds=1),
			start,
			start + timedelta(hours=23),
			start + timedelta(days=1),
		]
		for name, moment in zip(names, moments, strict=True):
			frappe.db.set_value(PRIMARY_DOCTYPE, name, "creation", moment, update_modified=False)
		offset = frappe.utils.get_datetime_in_timezone(frappe.utils.get_system_timezone()).utcoffset
		self.assertIsNotNone(offset())
		for operator, value, expected in (
			("between", ["2024-03-10", "2024-03-10"], names[1:3]),
			("on_or_before", "2024-03-10", names[:3]),
			("on_or_after", "2024-03-10", names[1:]),
			("between", ["2024-03-10 00:00:00", "2024-03-10 23:00:00"], names[1:3]),
			("between", ["0001-01-01", "9999-12-31"], names),
			("on_or_before", "9999-12-31 23:59:59.999999", names),
		):
			with self.subTest(operator=operator, value=value):
				groups = {"conditions": [{"field": "creation", "operator": operator, "value": value}]}
				found = self.names(filter_groups=groups, query=self.suffix) & set(names)
				self.assertEqual(found, set(expected))

	def test_date_filter_with_a_time_zone_uses_the_site_time(self):
		from zoneinfo import ZoneInfo

		name = min(self.entries)
		local = datetime(2024, 3, 10, 12, 0)
		frappe.db.set_value(PRIMARY_DOCTYPE, name, "creation", local, update_modified=False)
		utc = local.replace(tzinfo=ZoneInfo(frappe.utils.get_system_timezone())).astimezone(ZoneInfo("UTC"))
		for text in (utc.isoformat(), utc.strftime("%Y-%m-%dT%H:%M:%SZ")):
			with self.subTest(text=text):
				groups = {"conditions": [{"field": "creation", "operator": "between", "value": [text, text]}]}
				self.assertEqual(self.names(self.suffix, filter_groups=groups), {name})

	def test_date_filter_beyond_the_calendar_is_refused(self):
		for text in ("9999-12-31T23:59:59-23:00", "0001-01-01T00:00:00+23:00"):
			for key in ("creation_from", "creation_to"):
				with self.subTest(text=text, key=key), self.assertRaises(frappe.ValidationError):
					global_search("", filters={key: text})

	def test_filters_for_status_and_type(self):
		for operator, value, expected in (
			("exact", 0, len(self.entries)),
			("in", ["0", "1"], len(self.entries)),
			("in", ["1", "2"], 0),
		):
			groups = {"conditions": [{"field": "docstatus", "operator": operator, "value": value}]}
			self.assertEqual(len(self.names(self.suffix, filter_groups=groups)), expected)
		groups = {"conditions": [{"field": "type", "operator": "in", "value": ["EMAIL_PASSWORD"]}]}
		expected = {name for name, values in self.entries.items() if "email_address" in values}
		self.assertEqual(self.names(self.suffix, filter_groups=groups), expected)

	def test_dashboard_numbers_match_the_records(self):
		from frappe.desk.doctype.dashboard_chart.dashboard_chart import get as get_chart
		from frappe.desk.doctype.number_card.number_card import get_result

		total = frappe.db.count(PRIMARY_DOCTYPE)
		for chart in frappe.get_all("Dashboard Chart", {"module": "Datavault"}, pluck="name"):
			with self.subTest(chart=chart):
				data = get_chart(chart_name=chart, refresh=1)
				self.assertEqual(sum(data["datasets"][0]["values"]), total)
				# `get` reads the column's fieldtype, so a group-by chart can only use a docfield.
				fieldname = frappe.db.get_value("Dashboard Chart", chart, "group_by_based_on")
				counted = dict(zip(data["labels"], data["datasets"][0]["values"], strict=True))
				if fieldname == "type":
					self.assertEqual(
						counted["EMAIL_PASSWORD"],
						frappe.db.count(PRIMARY_DOCTYPE, {"type": "EMAIL_PASSWORD"}),
					)
		cards = frappe.get_all("Number Card", {"module": "Datavault"}, pluck="name")
		# Every card counts its own DocType, so a new card is checked the day it is added.
		self.assertTrue({"Datavault Entries", "Draft Entries"} <= set(cards))
		for card in cards:
			with self.subTest(card=card):
				doc = frappe.get_doc("Number Card", card)
				filters = json.loads(doc.filters_json or "[]")
				self.assertEqual(get_result(doc, filters), frappe.db.count(doc.document_type, filters))

	def test_user_permissions_limit_the_search(self):
		user = frappe.get_doc(
			{
				"doctype": "User",
				"email": f"dv-{self.suffix}@example.test",
				"first_name": "Datavault",
				"send_welcome_email": 0,
				"roles": [{"role": "System Manager"}],
			}
		).insert(ignore_permissions=True)
		name = next(name for name, values in self.entries.items() if "url_name" in values)
		frappe.get_doc(
			{"doctype": "User Permission", "user": user.name, "allow": PRIMARY_DOCTYPE, "for_value": name}
		).insert(ignore_permissions=True)
		with self.set_user(user.name):
			self.assertEqual(self.names(self.suffix), {name})
			self.assertEqual(self.names(""), {name})


@unittest.skipIf(frappe is None, "Frappe bench is not available")
class TestTransactions(_DatabaseTestCase):
	def test_failed_save_leaves_nothing_behind(self):
		username = f"user-{self.suffix}"
		with self.assertRaises(frappe.ValidationError):
			create_entry(
				data={"type": "USERNAME_PASSWORD"}, values={"username": username, "password": "x" * 141}
			)
		self.assertIsNone(lookup_value("username", username))
		# PostgreSQL refuses every statement after an error unless it was rolled back.
		entry = self.create(username=username, password=f"secret-{self.suffix}")
		with self.assertRaises(frappe.ValidationError):
			update_entry(entry["name"], values={"username": f"other-{self.suffix}", "password": "nul\x00"})
		self.assertIsNone(lookup_value("username", f"other-{self.suffix}"))
		self.assertEqual(get_entry(entry["name"])["username"], username)

	def test_two_updates_of_one_entry_never_mix(self):
		"""Both requests commit, so clean up here."""

		entry = self.create(username=f"user-{self.suffix}", password=f"start-{self.suffix}")
		frappe.db.commit()  # nosemgrep
		site, barrier, outcomes = frappe.local.site, threading.Barrier(2, timeout=60), [None, None]

		def work(index):
			frappe.init(site, force=True)
			try:
				frappe.connect()
				frappe.set_user("Administrator")
				barrier.wait()
				values = {"username": f"u{index}-{self.suffix}", "password": f"p{index}-{self.suffix}"}
				update_entry(entry["name"], values=values)
				frappe.db.commit()  # nosemgrep
				outcomes[index] = "saved"
			except Exception as exc:
				frappe.db.rollback()
				outcomes[index] = type(exc).__name__
			finally:
				frappe.destroy()

		try:
			threads = [threading.Thread(target=work, args=(index,)) for index in range(2)]
			for thread in threads:
				thread.start()
			for thread in threads:
				thread.join(timeout=120)
			frappe.db.rollback()
			self.assertIn("saved", outcomes)
			self.assertLessEqual(set(outcomes), {"saved", "ConcurrentUpdateError", "TimestampMismatchError"})
			stored = get_entry(entry["name"])
			pair = (stored["username"][:2], stored["password"][:2])
			self.assertIn(pair, {("u0", "p0"), ("u1", "p1")})
		finally:
			frappe.db.rollback()
			frappe.db.delete(PRIMARY_DOCTYPE, {"name": entry["name"]})
			for fieldname in ("username", "password"):
				doctype, value_field = VALUE_FIELDS[fieldname][:2]
				frappe.db.delete(doctype, {value_field: ["like", f"%{self.suffix}"]})
			frappe.db.commit()  # nosemgrep


@unittest.skipIf(frappe is None, "Frappe bench is not available")
class TestSchema(_DatabaseTestCase):
	def test_indexes_are_complete_and_repeatable(self):
		result = ensure_search_indexes()
		self.assertEqual(result["created"], [])
		expected = {"datavault_entry_username_name_idx", "datavault_entry_modified_name_idx"}
		if is_postgres():
			expected |= {"datavault_email_address_lower_idx", "datavault_ipv4_or_ipv6_lower_idx"}
			self.assertTrue(result["partial_search_indexed"])
		self.assertLessEqual(expected, set(result["already_present"]))

	def test_an_index_from_an_earlier_version_is_replaced(self):
		if not is_postgres():
			self.skipTest("Only PostgreSQL indexes contain an expression")
		frappe.db.sql_ddl('DROP INDEX "datavault_password_lower_text_idx"')
		frappe.db.sql_ddl(
			f'CREATE INDEX "datavault_password_text_idx" ON {table_name("Password Datavault")} (name)'
		)
		self.assertEqual(ensure_search_indexes()["created"], ["datavault_password_lower_text_idx"])
		self.assertFalse(
			frappe.db.sql("SELECT 1 FROM pg_class WHERE relname = 'datavault_password_text_idx'")
		)
		self.assertEqual(ensure_search_indexes()["created"], [])

	def test_values_are_unique_in_the_database_itself(self):
		for fieldname, (doctype, value_field, _alias, _label) in VALUE_FIELDS.items():
			with self.subTest(fieldname=fieldname):
				self.assertTrue(frappe.db.has_column(doctype, value_field))
				value = f"unique-{self.suffix}"
				frappe.db.bulk_insert(
					doctype, ["name", value_field], [(f"{fieldname}-1-{self.suffix}", value)]
				)
				frappe.db.bulk_insert(
					doctype,
					["name", value_field],
					[(f"{fieldname}-2-{self.suffix}", value)],
					ignore_duplicates=True,
				)
				self.assertEqual(frappe.db.count(doctype, {value_field: value}), 1)

	def test_query_plan_is_available(self):
		plan = query_plan(
			f"SELECT name FROM {table_name(PRIMARY_DOCTYPE)} WHERE name = %(name)s", {"name": "x"}
		)
		self.assertTrue(plan)

	def test_common_terms_do_not_read_a_whole_value_table_first(self):
		"""MariaDB took eight seconds for this with 500,000 values."""

		if is_postgres():
			self.skipTest("MariaDB rewrites these conditions, PostgreSQL does not")
		self.create(email_address=f"{self.suffix}@example.test", password=self.suffix)
		# No list of names, as for a term with very many matches.
		with patch("datavault.search.engine._MAX_LISTED_NAMES", 0):
			plan = explain_search(self.suffix)["plan"]
		steps = {row["select_type"] for row in plan}
		self.assertIn("DEPENDENT SUBQUERY", steps)
		self.assertNotIn("MATERIALIZED", steps)


@unittest.skipIf(frappe is None, "Frappe bench is not available")
class TestDocumentedDifferences(_DatabaseTestCase):
	"""What the databases do differently and Datavault does not hide. See docs/DATABASES.md."""

	def test_password_variants(self):
		"""MariaDB's column cannot hold them; the second must be refused, never replaced."""

		stored = find_or_create_value("Password Datavault", f"Secret-{self.suffix}")
		for variant in (f"secret-{self.suffix}", f"Sécret-{self.suffix}", f"Secret-{self.suffix} "):
			with self.subTest(variant=variant):
				if is_postgres():
					created = find_or_create_value("Password Datavault", variant)
					self.assertEqual(created["value"], variant)
					self.assertNotEqual(created["name"], stored["name"])
				else:
					with self.assertRaises(frappe.ValidationError):
						find_or_create_value("Password Datavault", variant)

	def test_addresses_that_only_the_collation_equates(self):
		"""MariaDB asked to repeat this request, which could never succeed."""

		stored = find_or_create_value("Email Datavault", f"straße-{self.suffix}@x.test")
		variant = f"STRASSE-{self.suffix}@x.test"
		if is_postgres():
			self.assertNotEqual(find_or_create_value("Email Datavault", variant)["name"], stored["name"])
		else:
			with self.assertRaisesRegex(frappe.ValidationError, "cannot be stored separately"):
				find_or_create_value("Email Datavault", variant)

	def test_accents_in_searches(self):
		entry = self.create(username=f"José-{self.suffix}", password=f"secret-{self.suffix}")
		self.assertEqual(self.names(f"username:JOSÉ-{self.suffix}"), {entry["name"]})
		expected = set() if is_postgres() else {entry["name"]}
		self.assertEqual(self.names(f"username:jose-{self.suffix}"), expected)


if __name__ == "__main__":
	unittest.main()
