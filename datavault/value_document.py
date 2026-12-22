"""Base controller for the eight existing specialized Datavault DocTypes."""

from __future__ import annotations

import frappe
from frappe.model.document import Document
from frappe.utils.html_utils import has_html_tags

from datavault.api.transactions import is_conflict, raise_conflict
from datavault.case_folding import equal_ignoring_case
from datavault.datavault_config import (
	DatavaultValidationError,
	get_field_label,
	normalize_value,
)
from datavault.translation import _


def _is_usable_name(doctype: str, value: str) -> bool:
	"""Return whether Frappe accepts this value as a document name."""

	return not ("<" in value or ">" in value or value == doctype or value.startswith(f"New {doctype}"))


class DatavaultValueDocument(Document):
	"""Shared behavior; subclasses declare the existing authoritative field."""

	value_field: str
	case_insensitive = False

	def before_insert(self):
		if self.flags.get("from_restore"):
			# Deleted Entries refer to this record by name, so a restored record
			# must get its old name back.
			self.flags.restored_name = self.name

	def before_naming(self):
		self._normalize_value_field()

	def _normalize_value_field(self):
		try:
			value = normalize_value(self.value_field, self.get(self.value_field))
		except DatavaultValidationError as exc:
			# Validation errors do not interpolate the supplied value.
			frappe.throw(str(exc), frappe.ValidationError)
		if not value:
			frappe.throw(
				_("{0} is required").format(get_field_label(self.value_field)), frappe.ValidationError
			)
		self.set(self.value_field, value)

	def autoname(self):
		value = self.get(self.value_field)
		restored_name = self.flags.get("restored_name")
		if restored_name and not frappe.db.exists(self.doctype, restored_name):
			self.name = restored_name
		elif self.value_field == "password":
			# Keep the internal Link identifier independent of the password text.
			# Frappe rejects some characters in document names; the Data field and
			# exports still contain the original plaintext password.
			self.name = frappe.generate_hash(length=32)
		elif not _is_usable_name(self.doctype, value) or frappe.db.exists(self.doctype, value):
			# A renamed legacy record can own a name equal to a new raw value but
			# have a different authoritative value.  Do not overwrite or reuse
			# that record: use an opaque name and let the unique-value check/recovery
			# handle a true duplicate.  Normal non-password names remain readable.
			self.name = frappe.generate_hash(length=32)
		else:
			self.name = value

	def validate(self):
		self._normalize_value_field()
		self._reject_html()
		self._validate_unique_value()

	def db_insert(self, *args, **kwargs):
		self._reserve_value()
		return super().db_insert(*args, **kwargs)

	def db_update(self, *args, **kwargs):
		if self.has_value_changed(self.value_field):
			self._reserve_value()
		return super().db_update(*args, **kwargs)

	def _reserve_value(self):
		"""Detect a simultaneous write of the same value without quoting the value.

		PostgreSQL's unique-key error contains the duplicate text, and Frappe prints
		every PostgreSQL error to the server log. ``ON CONFLICT`` waits for the other
		transaction like the real write would, but its error does not name the value.
		"""

		if frappe.db.db_type != "postgres":
			return
		reserved = f"reserve-{frappe.generate_hash(length=32)}"
		# The DocType and field names come from the subclass, not from the request.
		insert = f'INSERT INTO "tab{self.doctype}" ("name", "{self.value_field}")'  # nosemgrep
		query = insert + ' VALUES (%s, %s) ON CONFLICT DO NOTHING RETURNING "name"'
		try:
			inserted = frappe.db.sql(query, (reserved, self.get(self.value_field)))
		except Exception as exc:
			if is_conflict(exc):
				raise_conflict(exc)
			raise
		if not inserted:
			self._throw_duplicate()
		frappe.db.delete(self.doctype, {"name": reserved})

	def _throw_duplicate(self):
		frappe.throw(
			_("A matching {0} record already exists").format(get_field_label(self.value_field)),
			frappe.DuplicateEntryError,
		)

	def _reject_html(self):
		"""Refuse text that Frappe's XSS filter would silently rewrite on save."""

		if self.meta.get_field(self.value_field).get("ignore_xss_filter"):
			return
		value = self.get(self.value_field)
		if "<" in value and has_html_tags(value):
			frappe.throw(
				_("{0} cannot contain HTML tags").format(get_field_label(self.value_field)),
				frappe.ValidationError,
			)

	def _validate_unique_value(self):
		value = self.get(self.value_field)
		if self.case_insensitive:
			filters = [equal_ignoring_case(self.doctype, self.value_field, value)]
		else:
			filters = [[self.value_field, "=", value]]
		# Only an already-persisted document should exclude itself on update.
		if self.name and not self.is_new():
			filters.append(["name", "!=", self.name])
		existing = frappe.get_all(
			self.doctype,
			filters=filters,
			fields=["name"],
			limit=1,
			order_by="name asc",
		)
		if existing:
			self._throw_duplicate()
