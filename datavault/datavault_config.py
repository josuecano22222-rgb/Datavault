"""Shared Datavault metadata and validation rules.

This module deliberately has no Frappe import so the mapping and query parser can be
unit tested without a bench.  The DocType JSON files remain the database schema;
this file only describes how the existing fields are used.
"""

from __future__ import annotations

import ipaddress
from functools import lru_cache
from typing import Any

from datavault.translation import _

PRIMARY_DOCTYPE = "Datavault Entry"
PASSWORD_DOCTYPE = "Password Datavault"

# Private transport for short-lived grants issued by the server after it has
# resolved and authorized a value.  The token is validated in api.resolution;
# no raw/Link mode is accepted from the browser.
VALUE_GRANT_KEY = "__datavault_resolution_grants"
VALUE_GRANT_TTL_SECONDS = 300

# fieldname -> (DocType, authoritative value field, search alias, label)
VALUE_FIELDS: dict[str, tuple[str, str, str, str]] = {
	"url_name": ("URL Datavault", "url_name", "url", "URL"),
	"domain_name": ("Domain Datavault", "domain_name", "domain", "Domain"),
	"email_address": ("Email Datavault", "email_address", "email", "Email"),
	"username": ("Username Datavault", "username", "username", "Username"),
	"phone": ("Phone Datavault", "phone", "phone", "Phone"),
	"password": ("Password Datavault", "password", "password", "Password"),
	"ipv4_or_ipv6": ("IP Datavault", "ipv4_or_ipv6", "ip", "IP"),
	"unknown": ("Unknown Datavault", "unknown", "unknown", "Unknown"),
}

FIELD_ALIASES = {alias: fieldname for fieldname, (_, _, alias, _) in VALUE_FIELDS.items()}
FIELD_ALIASES.update({fieldname: fieldname for fieldname in VALUE_FIELDS})

# Unknown is not part of any existing combination type.  It remains an optional
# value so the already-existing Unknown Datavault records are not orphaned.
OPTIONAL_FIELDS = frozenset({"unknown"})

TYPE_FIELDS: dict[str, tuple[str, ...]] = {
	"USERNAME_PASSWORD": ("username", "password"),
	"EMAIL_PASSWORD": ("email_address", "password"),
	"PHONE_PASSWORD": ("phone", "password"),
	"URL_EMAIL_PASSWORD": ("url_name", "email_address", "password"),
	"URL_USERNAME_PASSWORD": ("url_name", "username", "password"),
	"URL_PHONE_PASSWORD": ("url_name", "phone", "password"),
	"DOMAIN_EMAIL_PASSWORD": ("domain_name", "email_address", "password"),
	"DOMAIN_USERNAME_PASSWORD": ("domain_name", "username", "password"),
	"DOMAIN_PHONE_PASSWORD": ("domain_name", "phone", "password"),
	"EMAIL_PASSWORD_IP": ("email_address", "password", "ipv4_or_ipv6"),
	"USERNAME_PASSWORD_IP": ("username", "password", "ipv4_or_ipv6"),
	"PHONE_PASSWORD_IP": ("phone", "password", "ipv4_or_ipv6"),
	"URL_DOMAIN_EMAIL_PASSWORD": ("url_name", "domain_name", "email_address", "password"),
	"URL_DOMAIN_USERNAME_PASSWORD": ("url_name", "domain_name", "username", "password"),
	"URL_DOMAIN_PHONE_PASSWORD": ("url_name", "domain_name", "phone", "password"),
	"URL_EMAIL_PASSWORD_IP": ("url_name", "email_address", "password", "ipv4_or_ipv6"),
	"URL_USERNAME_PASSWORD_IP": ("url_name", "username", "password", "ipv4_or_ipv6"),
	"URL_PHONE_PASSWORD_IP": ("url_name", "phone", "password", "ipv4_or_ipv6"),
	"DOMAIN_EMAIL_PASSWORD_IP": ("domain_name", "email_address", "password", "ipv4_or_ipv6"),
	"DOMAIN_USERNAME_PASSWORD_IP": ("domain_name", "username", "password", "ipv4_or_ipv6"),
	"DOMAIN_PHONE_PASSWORD_IP": ("domain_name", "phone", "password", "ipv4_or_ipv6"),
	"URL_DOMAIN_EMAIL_PASSWORD_IP": ("url_name", "domain_name", "email_address", "password", "ipv4_or_ipv6"),
	"URL_DOMAIN_USERNAME_PASSWORD_IP": ("url_name", "domain_name", "username", "password", "ipv4_or_ipv6"),
	"URL_DOMAIN_PHONE_PASSWORD_IP": ("url_name", "domain_name", "phone", "password", "ipv4_or_ipv6"),
}

# Cover every non-empty combination of login identifiers with optional URL,
# domain, and IP fields. Password remains mandatory for every credential entry.
# Keep the original 24 type names/order stable, then append the 32 types that
# combine two or more identifiers.
_IDENTITY_OPTIONS = (
	("EMAIL", "email_address"),
	("USERNAME", "username"),
	("PHONE", "phone"),
)
_CONTEXT_OPTIONS = (("URL", "url_name"), ("DOMAIN", "domain_name"))

for identity_mask in range(1, 1 << len(_IDENTITY_OPTIONS)):
	identity_tokens = [
		token for bit, (token, _) in enumerate(_IDENTITY_OPTIONS) if identity_mask & (1 << bit)
	]
	identity_fields = [
		fieldname for bit, (_, fieldname) in enumerate(_IDENTITY_OPTIONS) if identity_mask & (1 << bit)
	]
	for context_mask in range(1 << len(_CONTEXT_OPTIONS)):
		context_tokens = [
			token for bit, (token, _) in enumerate(_CONTEXT_OPTIONS) if context_mask & (1 << bit)
		]
		context_fields = [
			fieldname for bit, (_, fieldname) in enumerate(_CONTEXT_OPTIONS) if context_mask & (1 << bit)
		]
		for has_ip in (False, True):
			name_tokens = context_tokens + identity_tokens + ["PASSWORD"]
			fields = context_fields + identity_fields + ["password"]
			if has_ip:
				name_tokens.append("IP")
				fields.append("ipv4_or_ipv6")
			TYPE_FIELDS.setdefault("_".join(name_tokens), tuple(fields))

TYPE_OPTIONS = tuple(TYPE_FIELDS)
# Values that are the same whatever their letter case. Everything else, including
# passwords, must match exactly.
CASE_INSENSITIVE_VALUES = frozenset({"domain_name", "email_address", "ipv4_or_ipv6"})
SEARCH_MODES = ("exact", "partial", "prefix", "suffix", "multi", "boolean")
SEARCH_SCOPES = ("all", "url", "domain", "email", "username", "phone", "password", "ip", "unknown")
MAX_QUERY_LENGTH = 500
MAX_QUERY_TERMS = 50
MAX_PAGE_SIZE = 200
DEFAULT_PAGE_SIZE = 25
MAX_BULK_BATCH_SIZE = 100


class DatavaultValidationError(ValueError):
	"""A validation error that is safe to show without including secret values."""


def is_storable(text: str) -> bool:
	"""Whether both databases can store this text and a client can read it back.

	PostgreSQL has no NUL character, and half of a surrogate pair is not valid UTF-8.
	"""

	return "\x00" not in text and not any("\ud800" <= char <= "\udfff" for char in text)


@lru_cache(maxsize=1)
def get_type_mapping() -> dict[str, tuple[str, ...]]:
	"""Return an immutable-by-convention copy of the single type mapping."""

	return dict(TYPE_FIELDS)


def get_doctype_for_field(fieldname: str) -> str:
	try:
		return VALUE_FIELDS[fieldname][0]
	except KeyError:
		raise DatavaultValidationError(_("Unknown Datavault field")) from None


def get_value_field(fieldname: str) -> str:
	try:
		return VALUE_FIELDS[fieldname][1]
	except KeyError:
		raise DatavaultValidationError(_("Unknown Datavault field")) from None


def get_field_label(fieldname: str) -> str:
	try:
		return VALUE_FIELDS[fieldname][3]
	except KeyError:
		return fieldname.replace("_", " ").title()


def get_required_fields(combination_type: str) -> tuple[str, ...]:
	if combination_type not in TYPE_FIELDS:
		raise DatavaultValidationError(_("Select a valid Datavault combination type"))
	return TYPE_FIELDS[combination_type]


def get_visible_fields(combination_type: str) -> tuple[str, ...]:
	required = get_required_fields(combination_type)
	return tuple(field for field in VALUE_FIELDS if field in required or field in OPTIONAL_FIELDS)


def get_irrelevant_fields(combination_type: str) -> tuple[str, ...]:
	visible = set(get_visible_fields(combination_type))
	return tuple(field for field in VALUE_FIELDS if field not in visible)


def normalize_value(fieldname: str, value: Any) -> str:
	"""Validate values, trimming non-password fields but preserving password text.

	Domain/email matching is case-insensitive at lookup time; the original value is
	still stored. Passwords are never included in validation messages.
	"""

	if fieldname not in VALUE_FIELDS:
		raise DatavaultValidationError(_("Unknown Datavault field"))
	if value is None:
		return ""
	if isinstance(value, (dict, list, tuple, set)):
		raise DatavaultValidationError(_("{0} must be a scalar value").format(get_field_label(fieldname)))
	value = str(value)
	if fieldname != "password":
		value = value.strip()
	if not value.strip():
		return ""
	if not is_storable(value):
		raise DatavaultValidationError(
			_("{0} contains a character that cannot be stored").format(get_field_label(fieldname))
		)
	if len(value) > 140:
		# Do not interpolate value: it may be a password.
		raise DatavaultValidationError(_("{0} exceeds 140 characters").format(get_field_label(fieldname)))
	if fieldname == "ipv4_or_ipv6":
		try:
			ipaddress.ip_address(value)
		except ValueError:
			raise DatavaultValidationError(_("Enter a valid IPv4 or IPv6 address")) from None
	return value


def lookup_value_key(fieldname: str, value: str) -> str:
	"""Return the key deciding whether two values are the same.

	Domains, email addresses, and hexadecimal IPv6 digits ignore case. Everything
	else, including passwords, must match exactly.
	"""

	value = normalize_value(fieldname, value)
	if fieldname in CASE_INSENSITIVE_VALUES:
		# Like the databases. casefold() would also call "ß" and "ss" the same address.
		return value.lower()
	return value


def validate_combination(
	combination_type: str, values: dict[str, Any], *, clear_irrelevant: bool = False
) -> dict[str, str]:
	"""Validate required/irrelevant fields and return normalized values.

	When ``clear_irrelevant`` is true, irrelevant values are removed from the
	returned mapping.  The controller uses this to prevent stale Link values;
	API callers can instead reject them by inspecting the returned errors.
	"""

	required = set(get_required_fields(combination_type))
	visible = set(get_visible_fields(combination_type))
	normalized: dict[str, str] = {}
	errors: list[str] = []
	for fieldname in VALUE_FIELDS:
		value = normalize_value(fieldname, values.get(fieldname))
		if fieldname in required and not value:
			errors.append(_("{0} is required").format(get_field_label(fieldname)))
		elif fieldname not in visible and value:
			if clear_irrelevant:
				continue
			errors.append(_("{0} is not valid for this type").format(get_field_label(fieldname)))
		elif value:
			normalized[fieldname] = value
	if errors:
		raise DatavaultValidationError("; ".join(errors))
	return normalized


def public_value_metadata() -> list[dict[str, str]]:
	"""Metadata safe to send to the search UI."""

	return [
		{
			"fieldname": fieldname,
			"doctype": config[0],
			"value_field": config[1],
			"alias": config[2],
			"label": config[3],
		}
		for fieldname, config in VALUE_FIELDS.items()
	]
