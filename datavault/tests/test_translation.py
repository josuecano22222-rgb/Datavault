"""Standalone tests for the Frappe gettext adapter and the Arabic catalog.

The catalog test is the guard that matters before a release: every string the interfaces show has
a translation, every translation is still used, and a translation keeps the placeholders and the
markup of its source. It runs without a bench, which is where the catalog would otherwise drift.
"""

from __future__ import annotations

import re
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from datavault.tests.ui_strings import APP, po_entries, ui_strings
from datavault.translation import _

CATALOG = APP / "locale" / "ar.po"
# Correct as they are: product names, typed keywords, and format samples.
IDENTITY = {
	"",
	"Vault",
	"Datavault",
	"Datavault: {0}",
	"NOT",
	"NOT username:administrator",
	"YYYY-MM-DD",
	"email:example@domain.com  username:administrator",
	# File formats and the product's own name, shown as they are typed on disk.
	"sqlite",
	"datavault",
}
PLACEHOLDER = re.compile(r"\{[^}]*\}|%[sd]")
TAG = re.compile(r"</?[a-zA-Z][^>]*>")
# Properties that read backwards in a right-to-left interface; the logical ones follow the page.
PHYSICAL = re.compile(
	r"\b(text-align:\s*(?:left|right)|margin-(?:left|right)|padding-(?:left|right)"
	r"|border-(?:left|right)(?:-width|-color|-style)?\s*:)",
)


def catalog() -> list[dict[str, str]]:
	return po_entries(CATALOG.read_text(encoding="utf-8"))


class TranslationAdapterTests(unittest.TestCase):
	def test_arabic_po_has_required_gettext_header_dates(self):
		contents = CATALOG.read_text(encoding="utf-8")
		self.assertRegex(contents, r'"POT-Creation-Date: \d{4}-\d{2}-\d{2} \d{2}:\d{2}[^\n]*\\n"')
		self.assertIn('"Language: ar\\n"', contents)

	def test_messages_remain_usable_without_frappe(self):
		with patch.dict(sys.modules, {"frappe": None}):
			self.assertEqual(_("A source message"), "A source message")

	def test_translation_delegates_to_frappe(self):
		frappe = types.ModuleType("frappe")
		frappe._ = lambda message, **kwargs: f"translated:{message}:{kwargs.get('lang', '')}"
		with patch.dict(sys.modules, {"frappe": frappe}):
			self.assertEqual(_("A source message", lang="nl"), "translated:A source message:nl")

	def test_missing_frappe_translator_falls_back_to_source(self):
		with patch.dict(sys.modules, {"frappe": types.ModuleType("frappe")}):
			self.assertEqual(_("A source message"), "A source message")


class ArabicCatalogTests(unittest.TestCase):
	def setUp(self):
		self.entries = [entry for entry in catalog() if entry["msgid"]]
		self.translations = {entry["msgid"]: entry["msgstr"] for entry in self.entries}
		self.used = ui_strings()

	def test_the_catalog_parses_and_each_message_appears_once(self):
		self.assertTrue(self.entries, "the catalog is empty")
		self.assertEqual(len(self.entries), len(self.translations), "a msgid appears more than once in ar.po")

	def test_every_ui_string_has_a_translation(self):
		missing = sorted(set(self.used) - set(self.translations))
		self.assertEqual(missing, [], f"{len(missing)} interface strings have no Arabic entry")

	def test_no_translation_is_left_over_from_another_release(self):
		unused = sorted(set(self.translations) - set(self.used))
		self.assertEqual(unused, [], f"{len(unused)} catalog entries are no longer in any source")

	def test_no_translation_is_empty_or_the_english_source(self):
		offenders = [
			message
			for message, translated in self.translations.items()
			if not translated.strip() or (translated == message and message not in IDENTITY)
		]
		self.assertEqual(offenders, [], f"{len(offenders)} entries are empty or untranslated")

	def test_translations_keep_their_placeholders(self):
		offenders = []
		for message, translated in self.translations.items():
			expected = sorted(PLACEHOLDER.findall(message))
			found = sorted(PLACEHOLDER.findall(translated))
			if expected != found:
				offenders.append((message, expected, found))
		self.assertEqual(offenders, [], f"{len(offenders)} translations change their placeholders")

	def test_translations_keep_their_markup(self):
		offenders = []
		for message, translated in self.translations.items():
			if sorted(TAG.findall(message)) != sorted(TAG.findall(translated)):
				offenders.append(message)
		self.assertEqual(offenders, [], f"{len(offenders)} translations change their HTML tags")

	def test_translations_are_arabic(self):
		"""A translation with no Arabic letter at all is a missed string, not a decision."""
		arabic = re.compile(r"[\u0600-\u06ff]")
		offenders = [
			message
			for message, translated in self.translations.items()
			if message not in IDENTITY and not arabic.search(translated)
		]
		self.assertEqual(offenders, [], f"{len(offenders)} translations contain no Arabic")

	def test_the_desk_surfaces_are_covered_by_name(self):
		for message in (
			"Datavault Control Center",
			"Submitted Entries",
			"Draft Entries",
			"Vault Dashboard",
			"Import Cockpit (Studio)",
			"Vault Studio",
			"Entries by Domain",
		):
			with self.subTest(message=message):
				self.assertIn(message, self.translations)


class RuntimeCatalogTests(unittest.TestCase):
	"""Frappe v16 reads `translations/<lang>.csv`; `locale/<lang>.po` is the source it is built from."""

	CSV = APP / "translations" / "ar.csv"

	def rows(self):
		import csv

		with self.CSV.open(encoding="utf-8", newline="") as handle:
			return list(csv.reader(handle))

	def test_the_csv_frappe_loads_matches_the_po(self):
		table = {}
		for row in self.rows():
			self.assertEqual(len(row), 2, f"a row is not two columns: {row!r}")
			table[row[0]] = row[1]
		translations = {entry["msgid"]: entry["msgstr"] for entry in catalog() if entry["msgid"]}
		self.assertEqual(set(table), set(translations))
		# Frappe strips the translation it reads, so the CSV carries the stripped form.
		differences = [
			message for message, translated in translations.items() if table[message] != translated.strip()
		]
		self.assertEqual(differences, [])

	def test_no_row_is_empty(self):
		for row in self.rows():
			with self.subTest(source=row[0][:40]):
				self.assertTrue(row[0])
				self.assertTrue(row[1].strip())


class DirectionalStyleTests(unittest.TestCase):
	"""Arabic is right-to-left; physical `left`/`right` styles mirror the interface wrongly."""

	def test_app_styles_use_logical_properties(self):
		"""Source only: `public/dist` and `public/app_builds` are what `bench build` writes."""
		offenders = []
		for path in sorted(APP.rglob("*")):
			if path.suffix not in {".css", ".vue"} or {"dist", "app_builds"} & set(path.parts):
				continue
			for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
				if PHYSICAL.search(line):
					offenders.append(f"{path.relative_to(APP.parent).as_posix()}:{number}: {line.strip()}")
		self.assertEqual(offenders, [], "\n".join(offenders))

	def test_studio_pages_do_not_bind_a_translation(self):
		"""Studio text is verbatim: frappe v16 has no Studio extractor and no `t()` in a page scope.

		`studio/frontend/src/runtime/utils/globalUtils.ts` exports only `toast` and `call`, and prop
		values are evaluated against that scope, so `{{ t('…') }}` would resolve to nothing and the
		label would render empty. The Desk surfaces that carry the same information are translated.
		"""
		for path in sorted(APP.parent.glob("studio/*/studio_page/*/*.json")):
			body = path.read_text(encoding="utf-8")
			with self.subTest(page=path.parent.name):
				self.assertNotIn("{{ t(", body, f"{path} binds a translator Studio does not have")
				self.assertNotIn("{{ __(", body, f"{path} binds a translator Studio does not have")


if __name__ == "__main__":
	unittest.main()
