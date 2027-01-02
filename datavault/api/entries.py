"""Permission-aware APIs for Datavault Entry documents."""

from __future__ import annotations

import json
from typing import Any

import frappe

from datavault import import_cache
from datavault.api.security import (
	has_permission,
	is_true,
	require_authentication,
	require_permission,
)
from datavault.api.transactions import rollback_to_savepoint, run_with_retry
from datavault.api.values import lookup_import_link, lookup_value_for_entry, resolve_value_for_entry
from datavault.datavault_config import (
	OPTIONAL_FIELDS,
	PRIMARY_DOCTYPE,
	TYPE_FIELDS,
	VALUE_FIELDS,
	DatavaultValidationError,
	get_doctype_for_field,
	get_required_fields,
	get_type_mapping,
	get_visible_fields,
	normalize_value,
	public_value_metadata,
)
from datavault.translation import _

# How many Entry IDs to name when a spreadsheet row matches several.
_MAX_MATCHES = 5


def _object(value: Any, label: str) -> dict:
	if value is None:
		return {}
	if isinstance(value, str):
		try:
			value = json.loads(value)
		except (TypeError, ValueError):
			frappe.throw(_("{0} must be a JSON object").format(label), frappe.ValidationError)
	if not isinstance(value, dict):
		frappe.throw(_("{0} must be an object").format(label), frappe.ValidationError)
	return value


def _payload(data: Any = None, values: Any = None, links: Any = None) -> dict:
	payload = _object(data, "Entry data")
	if values is not None:
		payload["values"] = _object(values, "Values")
	if links is not None:
		payload["links"] = _object(links, "Links")
	payload["values"] = _object(payload.get("values"), "Values")
	payload["links"] = _object(payload.get("links"), "Links")
	for mapping_name in ("values", "links"):
		if set(payload[mapping_name]) - set(VALUE_FIELDS):
			frappe.throw(
				_("The {0} mapping contains unsupported fields").format(mapping_name), frappe.ValidationError
			)
	raw_fields = set(payload["values"]) | {field for field in VALUE_FIELDS if field in payload}
	overlap = raw_fields & set(payload["links"])
	if overlap:
		frappe.throw(_("A field cannot be both a raw value and an explicit Link"), frappe.ValidationError)
	allowed = {"type", "naming_series", "values", "links", "include_password", *VALUE_FIELDS}
	unknown = set(payload) - allowed
	if unknown:
		frappe.throw(_("The entry contains unsupported fields"), frappe.ValidationError)
	return payload


def _current_values(doc: Any = None) -> dict:
	if not doc:
		return {}
	return {fieldname: doc.get(fieldname) for fieldname in VALUE_FIELDS}


def _resolve_payload(payload: dict, doc: Any = None, *, import_names: bool = False) -> dict:
	combination_type = payload.get("type") or (doc.get("type") if doc else None)
	if combination_type not in TYPE_FIELDS:
		frappe.throw(_("Select a valid Datavault combination type"), frappe.ValidationError)
	raw_values = _current_values(doc)
	raw_values.update({field: payload[field] for field in VALUE_FIELDS if field in payload})
	raw_values.update(payload["values"])
	link_values = payload["links"]
	visible = set(get_visible_fields(combination_type))
	explicitly_supplied = {
		field
		for field in VALUE_FIELDS
		if field in payload or field in payload["values"] or field in link_values
	}
	old_visible: set[str] = set()
	if doc and doc.get("type") in TYPE_FIELDS:
		old_visible = set(get_visible_fields(doc.get("type")))
	resolved: dict[str, Any] = {}

	for fieldname in VALUE_FIELDS:
		if fieldname not in visible:
			resolved[fieldname] = None
			continue
		if fieldname in link_values:
			link = link_values[fieldname]
			if not link:
				resolved[fieldname] = None
				continue
			result = resolve_value_for_entry(
				get_doctype_for_field(fieldname),
				"",
				link_name=link,
			)
			resolved[fieldname] = result["name"]
			continue
		if fieldname in explicitly_supplied:
			value = raw_values[fieldname]
			if value is None or not str(value).strip():
				resolved[fieldname] = None
				continue
			result = resolve_value_for_entry(
				get_doctype_for_field(fieldname),
				value,
				# Spreadsheet imports have a deliberately narrow compatibility
				# exception: a non-password cell may name an existing record. Raw
				# value lookup still wins, and passwords never use this fallback.
				# Public create/update/resolve APIs keep import_names=False.
				allow_link_name=import_names and fieldname != "password",
			)
			resolved[fieldname] = result["name"]
			continue
		if doc and fieldname in old_visible:
			# An unchanged Link is already a document identifier.  Do not feed it
			# back into raw-value lookup/creation during a partial update.
			resolved[fieldname] = doc.get(fieldname) or None
		else:
			resolved[fieldname] = None

	# Link names are document identifiers, not raw values.  Validate required
	# presence here; the controller performs the final Link and type validation.
	missing = [field for field in get_required_fields(combination_type) if not resolved.get(field)]
	if missing:
		labels = ", ".join(field.replace("_", " ") for field in missing)
		frappe.throw(_("Required values are missing: {0}").format(labels), frappe.ValidationError)
	result = {
		"type": combination_type,
		"naming_series": payload.get("naming_series") or (doc.get("naming_series") if doc else "DER-.####"),
	}
	result.update(resolved)
	return result


def _save_entry(
	payload: dict, name: str | None = None, *, import_names: bool = False, full: bool = True
) -> dict:
	return run_with_retry(lambda: _save_entry_once(payload, name, import_names=import_names, full=full))


def _save_entry_once(
	payload: dict, name: str | None = None, *, import_names: bool = False, full: bool = True
) -> dict:
	"""Save one Entry.

	``full=False`` is what the import asks for: the new name and the type, not the whole document
	read back with every link resolved and every value permission checked. That read is one of the
	most expensive things in the row path, and the bulk importer only wants the name — it then used
	to read the document a second time for nothing.
	"""

	require_authentication()
	if name:
		doc = frappe.get_doc(PRIMARY_DOCTYPE, name)
		require_permission(PRIMARY_DOCTYPE, "write", doc=doc)
	else:
		doc = None
		require_permission(PRIMARY_DOCTYPE, "create")
	savepoint = f"datavault_entry_{frappe.generate_hash(length=8)}"
	frappe.db.savepoint(savepoint)
	try:
		data = _resolve_payload(payload, doc, import_names=import_names)
		if doc is None:
			doc = frappe.get_doc({"doctype": PRIMARY_DOCTYPE, **data})
		else:
			for fieldname, value in data.items():
				doc.set(fieldname, value)
		# Every visible value has been resolved by this trusted server-side
		# service.  Keep that fact in frappe.flags, never in a client-doc key.
		from datavault.api.resolution import mark_api_resolved

		mark_api_resolved(doc)
		if doc.is_new():
			doc.insert()
		else:
			doc.save()
		frappe.db.release_savepoint(savepoint)
	except Exception as exc:
		rollback_to_savepoint(savepoint, exc)
		raise
	# The Entries table moved, so a row that could not be matched a moment ago may match now: an
	# import's remembered failures are retracted here, once per write, rather than guessed at.
	cache = import_cache.current()
	if cache is not None:
		cache.forget_failures()
	if not full:
		return {"name": doc.name, "type": doc.get("type")}
	return get_entry(doc.name)


@frappe.whitelist()
def get_form_metadata():
	"""Return the single server-side mapping used by standard and Quick Entry forms."""

	require_authentication()
	if not (has_permission(PRIMARY_DOCTYPE, "read") or has_permission(PRIMARY_DOCTYPE, "create")):
		frappe.throw(_("You do not have permission to use the Datavault form"), frappe.PermissionError)
	return {
		"types": {key: list(value) for key, value in get_type_mapping().items()},
		"optional_fields": sorted(OPTIONAL_FIELDS),
		"fields": public_value_metadata(),
	}


@frappe.whitelist(methods=["POST"])
def resolve_link(
	doctype: str,
	value: str = "",
	link_name: str | None = None,
	name: str | None = None,
	include_password: bool = False,
	create: bool = False,
):
	"""Resolve a raw value or an explicit existing Link without returning a value.

	Use ``link_name`` for an existing document and ``value`` for newly typed raw
	input; ``create=1`` opts into creating a missing raw value.
	"""

	require_authentication()
	if name:
		doc = frappe.get_doc(PRIMARY_DOCTYPE, name)
		require_permission(PRIMARY_DOCTYPE, "write", doc=doc)
	else:
		require_permission(PRIMARY_DOCTYPE, "create")
	if link_name and value not in (None, ""):
		frappe.throw(_("Provide either a raw value or an explicit link_name"), frappe.ValidationError)
	result = resolve_value_for_entry(
		doctype,
		value or "",
		link_name=link_name,
		allow_create=is_true(create) and not link_name,
		allow_link_name=False,
	)
	from datavault.api.resolution import issue_grant

	grant = issue_grant(result["fieldname"], result["name"], entry_name=name)
	return {
		"name": result["name"],
		"doctype": result["doctype"],
		"fieldname": result["fieldname"],
		"grant": grant,
	}


@frappe.whitelist(methods=["POST"])
def create_entry(data: Any = None, values: Any = None, links: Any = None, include_password: bool = False):
	"""Create an entry from raw values and/or existing specialized Link names."""

	payload = _payload(data, values, links)
	payload["include_password"] = include_password
	return _save_entry(payload)


@frappe.whitelist(methods=["POST"])
def update_entry(
	name: str,
	data: Any = None,
	values: Any = None,
	links: Any = None,
	include_password: bool = False,
):
	"""Update an existing entry after checking write permission on that document."""

	payload = _payload(data, values, links)
	payload["include_password"] = include_password
	return _save_entry(payload, name=name)


# Fields that tell which Entry a spreadsheet row is about.
_IDENTIFYING_FIELDS = ("url_name", "domain_name", "email_address", "username", "phone", "ipv4_or_ipv6")


def _describe_target(row: dict) -> dict:
	return {
		"name": row["name"],
		"type": row["type"],
		"stored_fields": {fieldname for fieldname in VALUE_FIELDS if row.get(fieldname)},
	}


def find_import_entry(
	entry_name: str | None, values: dict[str, str], *, same_fields_only: bool = False
) -> dict | None:
	"""Find the one Entry that a spreadsheet row refers to.

	An ID is decisive. Without it, the Entry must have every identifying value of the
	row. Entries with further identifying values count only if none matches exactly, and
	not at all with ``same_fields_only``. ``frappe.get_list`` applies the permissions.
	"""

	require_authentication()
	require_permission(PRIMARY_DOCTYPE, "read")
	fields = ["name", "type", *VALUE_FIELDS]
	if entry_name:
		rows = frappe.get_list(PRIMARY_DOCTYPE, fields=fields, filters={"name": entry_name}, limit=1)
		return _describe_target(rows[0]) if rows else None

	# The note identifies an Entry only if nothing better is given.
	identifying = [field for field in _IDENTIFYING_FIELDS if values.get(field)] or (
		["unknown"] if values.get("unknown") else []
	)
	if not identifying:
		if same_fields_only:
			return None
		frappe.throw(
			_("The row needs an ID or a value that identifies the entry, such as an email address"),
			frappe.ValidationError,
		)
	cache = import_cache.current()
	key = (
		"target",
		tuple(identifying),
		tuple(values[field] for field in identifying),
		bool(same_fields_only),
	)
	if cache is not None:
		remembered = cache.failure(key)
		if remembered:
			# The same identifying values failed here a moment ago, and nothing has been written
			# since: the answer cannot have changed, and asking again costs two joined queries.
			frappe.throw(remembered, frappe.ValidationError)
	filters = []
	for fieldname in identifying:
		link = lookup_import_link(get_doctype_for_field(fieldname), values[fieldname])
		if not link:
			return None
		filters.append([fieldname, "=", link])

	def matching(extra: list) -> list[dict]:
		return frappe.get_list(
			PRIMARY_DOCTYPE, fields=fields, filters=filters + extra, order_by="name asc", limit=_MAX_MATCHES
		)

	others = [field for field in _IDENTIFYING_FIELDS if field not in identifying]
	matches = matching([[field, "is", "not set"] for field in others])
	if not matches and not same_fields_only:
		matches = matching([])
	if len(matches) > 1 and values.get("password"):
		# The same login may be stored with several passwords. If one of them is the
		# row's, the row is about that Entry and repeating an import changes nothing.
		link = lookup_import_link(get_doctype_for_field("password"), values["password"])
		matches = (link and matching([["password", "=", link]])) or matches
	if len(matches) > 1:
		names = ", ".join(str(row["name"]) for row in matches)
		message = _("Several entries match this row; add the ID of the right one: {0}").format(names)
		if cache is not None:
			cache.remember_failure(key, message)
		frappe.throw(message, frappe.ValidationError)
	return _describe_target(matches[0]) if matches else None


def create_import_entry(data: Any = None, values: Any = None, links: Any = None, full: bool = True):
	"""Create from spreadsheet cells, allowing only non-password name fallback.

	This is an internal provider entry point, not a whitelisted raw-value API.
	Permission checks and all other resolution rules are identical to create_entry.
	``full=False`` returns the name and type without reading the document back.
	"""

	payload = _payload(data, values, links)
	return _save_entry(payload, import_names=True, full=full)


def update_import_entry(
	name: str,
	data: Any = None,
	values: Any = None,
	links: Any = None,
	full: bool = True,
):
	"""Update from spreadsheet cells without weakening public raw APIs."""

	payload = _payload(data, values, links)
	return _save_entry(payload, name=name, import_names=True, full=full)


@frappe.whitelist()
def get_entry(name: str, include_password: bool = False):
	"""Return an entry with the stored values, including plaintext passwords."""

	require_authentication()
	require_permission(PRIMARY_DOCTYPE, "read")
	doc = frappe.get_doc(PRIMARY_DOCTYPE, name)
	if not frappe.has_permission(PRIMARY_DOCTYPE, ptype="read", doc=doc):
		frappe.throw(_("You do not have access to this entry"), frappe.PermissionError)
	# Import lazily so the source-only API tests can isolate this module without
	# loading the native query adapter.  Both sides of each Link need read access:
	# the Entry field and the specialized value field/record.
	from datavault.native_values import (
		can_read_entry_value,
		permitted_entry_fields,
		resolve_link_values,
	)

	primary_fields = ("type", "naming_series", "creation", "modified")
	permitted_primary = set(permitted_entry_fields(primary_fields))
	result = {"name": doc.name}
	for fieldname in primary_fields:
		if fieldname in permitted_primary:
			result[fieldname] = doc.get(fieldname)
		else:
			result[fieldname] = None
			if doc.get(fieldname) not in (None, ""):
				result[f"{fieldname}_unauthorized"] = True

	for fieldname in VALUE_FIELDS:
		link = doc.get(fieldname)
		if not link:
			result[fieldname] = None
			continue
		if not can_read_entry_value(fieldname):
			result[fieldname] = None
			result[f"{fieldname}_unauthorized"] = True
			continue
		link_key = str(link)
		values = resolve_link_values(fieldname, [link_key])
		if link_key not in values:
			result[fieldname] = None
			result[f"{fieldname}_unauthorized"] = True
			continue
		result[fieldname] = values[link_key]
		result[f"{fieldname}_name"] = link_key
	return result


@frappe.whitelist(methods=["POST"])
def validate_entry(data: Any = None, values: Any = None, links: Any = None, include_password: bool = False):
	"""Validate an entry payload without creating specialized or primary records."""

	require_authentication()
	require_permission(PRIMARY_DOCTYPE, "read")
	payload = _payload(data, values, links)
	payload["include_password"] = include_password
	combination_type = payload.get("type")
	if combination_type not in TYPE_FIELDS:
		frappe.throw(_("Select a valid Datavault combination type"), frappe.ValidationError)
	visible = set(get_visible_fields(combination_type))
	required = set(get_required_fields(combination_type))
	raw = {
		field: payload["values"].get(field, payload.get(field))
		for field in VALUE_FIELDS
		if field in payload["values"] or field in payload
	}
	link_values = payload["links"]
	normalized = {}
	try:
		for fieldname, value in raw.items():
			if fieldname not in visible and value not in (None, ""):
				frappe.throw(
					_("{0} is not valid for this type").format(fieldname.replace("_", " ")),
					frappe.ValidationError,
				)
			normalized[fieldname] = normalize_value(fieldname, value)
	except DatavaultValidationError as exc:
		frappe.throw(str(exc), frappe.ValidationError)
	for fieldname in required:
		if not normalized.get(fieldname) and not link_values.get(fieldname):
			frappe.throw(_("{0} is required").format(fieldname.replace("_", " ")), frappe.ValidationError)
	for fieldname, link in link_values.items():
		if fieldname not in visible and link:
			frappe.throw(
				_("{0} is not valid for this type").format(fieldname.replace("_", " ")),
				frappe.ValidationError,
			)
		if link:
			# A Link-only resolution cannot create a record; it verifies that the
			# selected document exists and is readable by the current user.
			resolve_value_for_entry(get_doctype_for_field(fieldname), "", link_name=link)

	from datavault.native_values import can_read_entry_value

	would_create = []
	not_checked = []
	for fieldname, value in normalized.items():
		if not value or fieldname in link_values:
			continue
		if not can_read_entry_value(fieldname):
			# Reporting a match would let the caller test guesses against values
			# they are not allowed to read.
			not_checked.append(fieldname)
			continue
		doctype = get_doctype_for_field(fieldname)
		row = lookup_value_for_entry(doctype, value)
		if not row:
			would_create.append(fieldname)
	return {
		"valid": True,
		"type": combination_type,
		"would_create": would_create,
		"not_checked": not_checked,
	}
