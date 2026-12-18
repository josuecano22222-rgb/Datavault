"""Application-level permission checks for Datavault Desk navigation."""

from __future__ import annotations

import frappe

from datavault.datavault_config import PRIMARY_DOCTYPE


def has_app_permission() -> bool:
	"""Show Datavault only to users who can read or create an Entry.

	Individual specialized values are checked separately by the search, export,
	and print services. This hook never grants access to a password or value
	DocType; it only controls whether the application shell is visible.
	"""

	user = getattr(frappe.session, "user", None)
	if not user or user == "Guest":
		return False
	return bool(
		frappe.has_permission(PRIMARY_DOCTYPE, ptype="read")
		or frappe.has_permission(PRIMARY_DOCTYPE, ptype="create")
	)
