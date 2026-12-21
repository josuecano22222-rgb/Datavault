"""Base controller for the eight existing specialized Datavault DocTypes."""

from __future__ import annotations

import frappe
from frappe.model.document import Document
from frappe.utils.html_utils import has_html_tags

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
		lookup = value
		if self.case_insensitive:
			lookup = lookup.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
		filters = [[self.value_field, "like" if self.case_insensitive else "=", lookup]]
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
			frappe.throw(
				_("A matching {0} record already exists").format(get_field_label(self.value_field)),
				frappe.DuplicateEntryError,
			)
