"""Lookup and creation services for the existing specialized Datavault DocTypes."""

from __future__ import annotations

from typing import Any

import frappe

from datavault import import_cache
from datavault.api.security import has_permission, require_authentication, require_permission
from datavault.api.transactions import (
	discard_messages,
	message_count,
	raise_conflict,
	rollback_to_savepoint,
	run_with_retry,
)
from datavault.database import equal_ignoring_case
from datavault.datavault_config import (
	CASE_INSENSITIVE_VALUES,
	FIELD_ALIASES,
	VALUE_FIELDS,
	DatavaultValidationError,
	get_field_label,
	lookup_value_key,
	normalize_value,
)
from datavault.native_values import can_read_value
from datavault.translation import _


def _resolve_field(doctype: str) -> str:
	if doctype in VALUE_FIELDS:
		return doctype
	if doctype in FIELD_ALIASES:
		return FIELD_ALIASES[doctype]
	for fieldname, config in VALUE_FIELDS.items():
		if config[0] == doctype:
			return fieldname
	frappe.throw(_("Unknown specialized Datavault DocType"), frappe.ValidationError)


def _normalize(fieldname: str, value: Any) -> str:
	try:
		return normalize_value(fieldname, value)
	except DatavaultValidationError as exc:
		frappe.throw(str(exc), frappe.ValidationError)


def _cache_key(fieldname: str, value: str, reject_variant: bool) -> tuple:
	# The flags decide the answer, so they are part of the question: a lookup that accepts a variant
	# and one that refuses it must not share an entry.
	return (fieldname, value, bool(reject_variant))


def _find_by_value(
	fieldname: str,
	value: str,
	*,
	include_value: bool = True,
	check_value_permission: bool | None = None,
	reject_variant: bool = True,
):
	doctype, value_field, _value_label, _entry_field = VALUE_FIELDS[fieldname]
	require_permission(doctype, "read")
	if check_value_permission is None:
		# Internal Entry-save lookups deliberately request only the Link name.
		# Public callers opt into the check explicitly below.
		check_value_permission = include_value
	if check_value_permission and not can_read_value(fieldname):
		frappe.throw(_("You do not have permission to read this value field"), frappe.PermissionError)
	value = _normalize(fieldname, value)
	if not value:
		frappe.throw(_("{0} is required").format(get_field_label(fieldname)), frappe.ValidationError)
	# An import asks this question once per value of every row; the answer cannot change while the
	# same lane imports, because a value record's name never changes. Only the name is cached, so
	# nothing a caller without value permission may not see is ever held in memory.
	cache = import_cache.current() if not include_value else None
	key = _cache_key(fieldname, value, reject_variant)
	if cache is not None:
		remembered = cache.link(key)
		if remembered:
			return {"name": remembered}
	if fieldname in CASE_INSENSITIVE_VALUES:
		filters = [equal_ignoring_case(doctype, value_field, value)]
	else:
		filters = [[value_field, "=", value]]
	rows = frappe.get_list(
		doctype,
		fields=["name"] + ([value_field] if include_value else []),
		filters=filters,
		order_by="name asc",
		limit_page_length=20,
	)
	if cache is not None and len(rows) == 1:
		# Held back until the exact-match check below has agreed: a collation hit that is only a
		# case variant is not the record the row means.
		candidate = rows[0].get("name")
	if len(rows) > 1:
		# Older versions, and direct writes on PostgreSQL, could store one address in
		# several cases. The one written exactly like the request is then meant.
		stored_values = dict(
			frappe.get_all(
				doctype,
				filters={"name": ["in", [row.get("name") for row in rows]]},
				fields=["name", value_field],
				as_list=True,
			)
		)
		exact = [row for row in rows if stored_values.get(row.get("name")) == value]
		rows = exact or rows
	if len(rows) > 1:
		frappe.throw(
			_("Multiple matching specialized records exist; contact an administrator"), frappe.ValidationError
		)
	if not rows:
		return None
	# The database collation also matches values that differ in case, accents, or
	# trailing spaces. Linking one of those would silently store another password.
	# The stored value is read only for this comparison and never returned.
	stored = rows[0].get(value_field) if include_value else None
	if stored is None:
		stored = frappe.db.get_value(doctype, rows[0].get("name"), value_field)
	if lookup_value_key(fieldname, stored) == lookup_value_key(fieldname, value):
		if cache is not None:
			cache.remember_link(key, candidate)
		return rows[0]
	if reject_variant:
		frappe.throw(
			_(
				"A {0} that differs only in letter case, accents, or trailing spaces already exists. "
				"The new value was not saved because it cannot be stored separately."
			).format(get_field_label(fieldname)),
			frappe.ValidationError,
		)
	return None


def _find_by_name(fieldname: str, name: str, *, include_value: bool = True):
	if not isinstance(name, str) or not name.strip():
		frappe.throw(_("A specialized record name is required"), frappe.ValidationError)
	doctype, value_field, _value_label, _entry_field = VALUE_FIELDS[fieldname]
	require_permission(doctype, "read")
	if include_value and not can_read_value(fieldname):
		frappe.throw(_("You do not have permission to read this value field"), frappe.PermissionError)
	rows = frappe.get_list(
		doctype,
		fields=["name"] + ([value_field] if include_value else []),
		filters={"name": name},
		limit_page_length=1,
	)
	return rows[0] if rows else None


def _serialize(fieldname: str, row: Any, *, return_value: bool = True) -> dict:
	doctype, value_field, _value_label, _entry_field = VALUE_FIELDS[fieldname]
	result = {
		"name": row.get("name"),
		"doctype": doctype,
		"fieldname": fieldname,
	}
	if return_value:
		# Keep the response shape without ever serializing an unreadable value.
		result["value"] = row.get(value_field) if can_read_value(fieldname) else None
	return result


def _create_value(
	fieldname: str,
	value: str,
	*,
	return_value: bool = True,
	include_value: bool = True,
) -> dict:
	doctype, value_field, _value_label, _entry_field = VALUE_FIELDS[fieldname]
	value = _normalize(fieldname, value)
	if not value:
		frappe.throw(_("{0} is required").format(get_field_label(fieldname)), frappe.ValidationError)
	require_permission(doctype, "read")
	require_permission(doctype, "create")

	# A savepoint contains a failed concurrent insert without rolling back the
	# caller's entry transaction. Both exception classes represent uniqueness
	# violations: DuplicateEntryError can be the primary-name collision, while
	# UniqueValidationError can be the unique value-field collision.
	savepoint = f"datavault_value_{frappe.generate_hash(length=8)}"
	frappe.db.savepoint(savepoint)
	messages = message_count()
	try:
		doc = frappe.get_doc({"doctype": doctype, value_field: value})
		doc.insert()
	except (frappe.DuplicateEntryError, frappe.UniqueValidationError) as exc:
		rollback_to_savepoint(savepoint, exc)
		# Frappe has already queued a "must be unique" message for the browser.
		discard_messages(messages)
		# Re-read after rollback and reuse only the matching value record. Other
		# exceptions are deliberately not hidden by this recovery path.
		existing = _find_by_value(
			fieldname,
			value,
			include_value=include_value or return_value,
		)
		if existing:
			return _serialize(fieldname, existing, return_value=return_value)
		# The database rejected a duplicate that this transaction cannot see: it was
		# committed after our snapshot was taken. Only a new transaction can use it.
		raise_conflict(exc)
	except Exception as exc:
		rollback_to_savepoint(savepoint, exc)
		raise
	else:
		frappe.db.release_savepoint(savepoint)

	row = {"name": doc.name}
	if include_value or return_value:
		row[value_field] = doc.get(value_field)
	return _serialize(fieldname, row, return_value=return_value)


@frappe.whitelist(methods=["POST"])
def lookup_value(doctype: str, value: str, include_password: bool = False, return_value: bool = True):
	"""Look up a raw authoritative value, returning its plaintext value by default.

	``include_password`` is retained for compatibility with older callers; it no
	longer enables or disables access because passwords are plain text for now.
	Document names are not raw values; use an explicit Link lookup for those.
	"""

	require_authentication()
	fieldname = _resolve_field(doctype)
	value = _normalize(fieldname, value)
	row = _find_by_value(
		fieldname,
		value,
		include_value=return_value,
		check_value_permission=True,
		reject_variant=False,
	)
	if not row:
		return None
	return _serialize(fieldname, row, return_value=return_value)


def _find_or_create_value(
	doctype: str,
	value: str,
	link_name: str | None = None,
	return_value: bool = False,
	include_value: bool = True,
	allow_create: bool = True,
	allow_link_name: bool = False,
):
	"""Return an existing specialized record or create it with permission checks.

	Raw values are matched only against the authoritative value field. Existing
	document names require an explicit ``link_name`` except for the spreadsheet
	provider's narrow non-password compatibility option. Public raw APIs never
	enable that option.
	"""

	require_authentication()
	fieldname = _resolve_field(doctype)
	include_value = include_value or return_value
	if link_name:
		row = _find_by_name(fieldname, link_name, include_value=include_value)
		if not row:
			frappe.throw(_("The selected specialized record does not exist"), frappe.ValidationError)
		return _serialize(fieldname, row, return_value=return_value)

	value = _normalize(fieldname, value)
	row = _find_by_value(fieldname, value, include_value=include_value)
	if row:
		return _serialize(fieldname, row, return_value=return_value)
	# A document name is not normally a raw value. The optional branch is only
	# enabled by the spreadsheet provider for non-password fields; Entry model
	# saves, public raw APIs, and password imports leave it disabled.
	if allow_link_name:
		row = _find_by_name(fieldname, value, include_value=include_value)
		if row:
			return _serialize(fieldname, row, return_value=return_value)
	if not allow_create:
		frappe.throw(_("No matching specialized record exists"), frappe.ValidationError)
	created = _create_value(
		fieldname,
		value,
		return_value=return_value,
		include_value=include_value,
	)
	cache = import_cache.current()
	if cache is not None and not include_value and not return_value:
		cache.remember_link(_cache_key(fieldname, value, True), created.get("name"))
		cache.remember_link(_cache_key(fieldname, value, False), created.get("name"))
	return created


@frappe.whitelist(methods=["POST"])
def find_or_create_value(
	doctype: str,
	value: str,
	link_name: str | None = None,
	include_password: bool = False,
	return_value: bool = True,
):
	"""Return a specialized record and its stored plaintext value by default."""

	return run_with_retry(
		lambda: _find_or_create_value(
			doctype,
			value,
			link_name=link_name,
			return_value=return_value,
			include_value=True,
		)
	)


def resolve_value_for_entry(
	doctype: str,
	value: str,
	link_name: str | None = None,
	include_password: bool = False,
	allow_create: bool = True,
	allow_link_name: bool = False,
):
	"""Internal entry-save resolver; returns only a Link name, never a value payload.

	Raw input is value-only by default. ``link_name`` is the explicit way to
	select an existing specialized record. ``allow_link_name`` is reserved for
	the spreadsheet provider's non-password compatibility path.
	"""

	return _find_or_create_value(
		doctype,
		value,
		link_name=link_name,
		return_value=False,
		include_value=False,
		allow_create=allow_create,
		allow_link_name=allow_link_name,
	)


def lookup_value_for_entry(doctype: str, value: str):
	"""Internal raw-value-only lookup for dry-run entry validation."""

	require_authentication()
	fieldname = _resolve_field(doctype)
	return _find_by_value(fieldname, value, include_value=False, check_value_permission=False)


def lookup_import_link(doctype: str, value: str) -> str | None:
	"""Return the record a spreadsheet cell refers to, without creating one.

	This follows the import's rules: the stored value decides, and a non-password cell
	may otherwise be the name of an existing record.
	"""

	fieldname = _resolve_field(doctype)
	row = _find_by_value(
		fieldname, value, include_value=False, check_value_permission=False, reject_variant=False
	)
	if not row and fieldname != "password":
		row = _find_by_name(fieldname, value, include_value=False)
	return row.get("name") if row else None


def prefetch_import_links(pairs: dict[str, list[str]]) -> int:
	"""Resolve a whole batch's values with one query per field, before its rows are written.

	A batch of five hundred rows repeats a few hundred distinct values, and each one used to be
	its own lookup: five hundred queries to answer what one ``IN (…)`` answers. This warms the
	lane's cache with the same evidence the single-row lookup would have gathered — the record's
	name and its stored value — and applies the same rules: only an exact match is remembered, a
	value with several collation variants is left to the single-row path (which knows how to
	call it a conflict), and nothing here decides a row's fate.

	Returns the number of queries it cost, for the job's closing log line.
	"""

	cache = import_cache.current()
	if cache is None or not pairs:
		return 0
	asked = 0
	for fieldname, values in pairs.items():
		if fieldname not in VALUE_FIELDS or fieldname in CASE_INSENSITIVE_VALUES:
			# A case-insensitive field needs the per-value exact-match check, and a bulk
			# ``IN`` would also match its variants; those values stay uncached.
			continue
		doctype, value_field, _value_label, _entry_field = VALUE_FIELDS[fieldname]
		require_permission(doctype, "read")
		wanted: list[str] = []
		for value in values:
			if not isinstance(value, str) or not value:
				continue
			try:
				normalized = normalize_value(fieldname, value)
			except DatavaultValidationError:
				# The row will report this itself; a prefetch never fails an import.
				continue
			if not normalized or cache.link(_cache_key(fieldname, normalized, False)):
				continue
			if normalized not in wanted:
				wanted.append(normalized)
		if not wanted:
			continue
		rows = frappe.get_list(
			doctype,
			fields=["name", value_field],
			filters=[[value_field, "in", wanted]],
			order_by="name asc",
			limit_page_length=len(wanted) + 20,
		)
		asked += 1
		found: dict[str, str] = {}
		ambiguous: set[str] = set()
		for row in rows:
			key = lookup_value_key(fieldname, row.get(value_field))
			if key in found:
				ambiguous.add(key)
			found[key] = row.get("name")
		for normalized in wanted:
			key = lookup_value_key(fieldname, normalized)
			name = found.get(key)
			if name and key not in ambiguous:
				cache.remember_link(_cache_key(fieldname, normalized, False), name)
	return asked


@frappe.whitelist()
def get_value_metadata(doctype: str | None = None):
	"""Return non-sensitive metadata for the value services and form controls."""

	require_authentication()
	if doctype:
		fieldname = _resolve_field(doctype)
		fields = [fieldname]
	else:
		fields = list(VALUE_FIELDS)
	result = []
	for fieldname in fields:
		doctype_name, value_field, alias, label = VALUE_FIELDS[fieldname]
		result.append(
			{
				"fieldname": fieldname,
				"doctype": doctype_name,
				"value_field": value_field,
				"alias": alias,
				"label": label,
				"can_read": can_read_value(fieldname),
				"can_create": has_permission(doctype_name, "create"),
			}
		)
	return result
