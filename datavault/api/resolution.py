"""Server-side resolution state for Datavault Entry values.

A normal form request can contain arbitrary private-looking keys.  Raw/Link
intent is therefore never accepted from such a key.  The form receives a
short-lived, opaque grant only after the server has resolved and authorized a
value.  Grants are bound to the user, Entry, field, and final Link name.
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from typing import Any

import frappe

from datavault.datavault_config import VALUE_FIELDS, VALUE_GRANT_KEY, VALUE_GRANT_TTL_SECONDS
from datavault.translation import _

_STATE_FLAG = "datavault_entry_resolution_state"


def _user() -> str:
	user = getattr(frappe.session, "user", None)
	if not user or user == "Guest":
		frappe.throw(_("Authentication is required"), frappe.PermissionError)
	return user


def _grant_cache_key(token: str) -> str:
	return f"datavault:entry-value-grant:{token}"


def issue_grant(fieldname: str, link_name: str, entry_name: str | None = None) -> str:
	"""Issue an opaque grant for an already resolved, authorized Link."""

	if fieldname not in VALUE_FIELDS or not isinstance(link_name, str) or not link_name:
		frappe.throw(_("Invalid Datavault value resolution"), frappe.ValidationError)
	user = _user()
	token = frappe.generate_hash(length=32)
	record = {
		"user": user,
		"fieldname": fieldname,
		"link_name": link_name,
		# New Entry names are assigned by Frappe after the browser request.  A
		# null entry binding is therefore restricted to documents still new in
		# the save request; existing Entries require an exact name match.
		"entry_name": entry_name or None,
		"issued_at": time.time(),
	}
	frappe.cache().set_value(
		_grant_cache_key(token),
		record,
		expires_in_sec=VALUE_GRANT_TTL_SECONDS,
	)
	return token


def get_document_grant(doc: Any, fieldname: str, value: Any) -> Mapping[str, Any] | None:
	"""Return a valid grant for this exact document field/value, if supplied.

		The token is client transport, not client authority.  Every field is checked
		against the server-side cache record and the current user.  Invalid or
	expired grants fail closed instead of silently selecting a Link.
	"""

	grants = doc.get(VALUE_GRANT_KEY)
	if grants is None:
		return None
	if not isinstance(grants, Mapping):
		frappe.throw(_("Invalid Datavault value resolution grants"), frappe.ValidationError)
	if fieldname not in grants:
		return None
	token = grants[fieldname]
	if not isinstance(token, str) or not token:
		frappe.throw(_("Invalid Datavault value resolution grant"), frappe.ValidationError)
	# Frappe can serve this from its process-local cache when Redis is unavailable.
	# The issued timestamp below enforces the TTL in either cache mode.
	record = frappe.cache().get_value(_grant_cache_key(token))
	if not isinstance(record, Mapping):
		frappe.throw(
			_("The value resolution grant expired; please select the value again"), frappe.ValidationError
		)
	issued_at = record.get("issued_at")
	if not isinstance(issued_at, (int, float)) or not 0 <= time.time() - issued_at <= VALUE_GRANT_TTL_SECONDS:
		frappe.throw(
			_("The value resolution grant expired; please select the value again"), frappe.ValidationError
		)
	expected_entry = None if doc.is_new() else doc.name
	expected = {
		"user": _user(),
		"fieldname": fieldname,
		"link_name": value,
		"entry_name": expected_entry,
	}
	if any(record.get(key) != expected_value for key, expected_value in expected.items()):
		frappe.throw(_("The value resolution grant does not match this Entry"), frappe.ValidationError)
	return record


def mark_api_resolved(doc: Any) -> None:
	"""Mark a document whose values were all resolved by a trusted API call."""

	state = frappe.flags.get(_STATE_FLAG, {})
	if not isinstance(state, dict):
		state = {}
	state[id(doc)] = {
		"api_resolved": True,
		"complete": False,
		"fingerprint": _fingerprint(doc),
	}
	frappe.flags[_STATE_FLAG] = state


def _state(doc: Any) -> dict:
	state = frappe.flags.get(_STATE_FLAG, {})
	if not isinstance(state, dict):
		return {}
	return state.get(id(doc), {})


def _fingerprint(doc: Any) -> tuple:
	return (
		doc.get("type"),
		tuple((fieldname, doc.get(fieldname)) for fieldname in VALUE_FIELDS),
	)


def api_resolved(doc: Any) -> bool:
	state = _state(doc)
	# Once a save has completed, a later mutation in the same request must go
	# through the normal raw/Link logic instead of inheriting API trust.
	return bool(
		state.get("api_resolved")
		and not state.get("complete")
		and state.get("fingerprint") == _fingerprint(doc)
	)


def resolution_complete(doc: Any) -> bool:
	state = _state(doc)
	return bool(state.get("complete") and state.get("fingerprint") == _fingerprint(doc))


def mark_resolution_complete(doc: Any) -> None:
	state = frappe.flags.get(_STATE_FLAG, {})
	if not isinstance(state, dict):
		state = {}
	current = state.get(id(doc), {})
	if not isinstance(current, dict):
		current = {}
	current["complete"] = True
	current["fingerprint"] = _fingerprint(doc)
	state[id(doc)] = current
	frappe.flags[_STATE_FLAG] = state


def clear_resolution_state(doc: Any) -> None:
	state = frappe.flags.get(_STATE_FLAG, {})
	if isinstance(state, dict):
		state.pop(id(doc), None)
		frappe.flags[_STATE_FLAG] = state
