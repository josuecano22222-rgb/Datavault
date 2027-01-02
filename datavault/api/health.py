"""One answer to "is Datavault whole on this site?", for operators and for the Desk page.

`datavault.checks.verify_install` prints that answer on the bench host; this endpoint is the same
report behind a permission check, plus the counts and the engine a person looking at a slow or
half-installed site asks for next. It only reads: no index is created, no document is written.
"""

from __future__ import annotations

import frappe

from datavault import __version__
from datavault.api.permission import has_app_permission
from datavault.checks import (
	index_report,
	missing_documents,
	shipped_documents,
	studio_report,
	translation_report,
)
from datavault.database import engine
from datavault.datavault_config import PRIMARY_DOCTYPE, VALUE_FIELDS
from datavault.translation import _


def _count(doctype: str) -> int | None:
	"""A DocType that was never migrated has no table, which is a fact here, not an error."""

	try:
		return int(frappe.db.count(doctype))
	except Exception:
		return None


def value_doctypes() -> list[str]:
	return sorted({config[0] for config in VALUE_FIELDS.values()})


@frappe.whitelist()
def vault_health() -> dict:
	"""What is installed, what is missing, and how much data each surface holds."""

	if not has_app_permission():
		frappe.throw(_("Not permitted"), frappe.PermissionError)

	documents = shipped_documents()
	missing = missing_documents(documents)
	studio = studio_report()
	indexes = index_report()
	translations = translation_report()
	counts = {PRIMARY_DOCTYPE: _count(PRIMARY_DOCTYPE)}
	for doctype in value_doctypes():
		counts[doctype] = _count(doctype)

	report = {
		"app": "datavault",
		"version": __version__,
		"site": getattr(getattr(frappe, "local", None), "site", None),
		"engine": engine(),
		"documents": {"expected": len(documents), "missing": missing},
		"studio": studio,
		"indexes": indexes,
		"translations": translations,
		"counts": counts,
	}
	report["ok"] = bool(
		not missing
		and studio["ok"]
		and translations["present"]
		and not indexes.get("error")
		and not indexes.get("missing")
	)
	return report
