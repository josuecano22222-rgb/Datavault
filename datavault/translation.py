"""Frappe-aware gettext helper with a safe fallback for standalone utilities/tests.

Frappe's Babel extractor recognizes calls to ``_`` throughout Python sources;
when this app is imported outside a Frappe site (for example, parser unit tests),
messages remain unchanged instead of making Frappe a hard dependency.
"""

from __future__ import annotations

from typing import Any


def _(message: str, *args: Any, **kwargs: Any) -> str:
	"""Translate a source message through Frappe when the framework is available."""

	try:
		import frappe

		translate = getattr(frappe, "_", None)
	except ImportError:
		translate = None

	if translate is None:
		return message
	return translate(message, *args, **kwargs)
