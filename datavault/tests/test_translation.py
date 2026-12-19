"""Standalone tests for the Frappe gettext adapter."""

from __future__ import annotations

import sys
import types
import unittest
from unittest.mock import patch

from datavault.translation import _


class TranslationAdapterTests(unittest.TestCase):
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


if __name__ == "__main__":
	unittest.main()
