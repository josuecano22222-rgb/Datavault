# Copyright (c) 2026, Datavault and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document

from datavault.datavault_config import (
	TYPE_FIELDS,
	VALUE_FIELDS,
	get_doctype_for_field,
	get_required_fields,
	get_visible_fields,
)
from datavault.translation import _


class DatavaultEntry(Document):
	def before_print(self, print_settings=None):
		"""Prepare raw values only after Frappe has validated print access."""

		from datavault.printing import get_entry_print_context

		context = get_entry_print_context(self)
		self.datavault_print_rows = context["rows"]
		self.datavault_print_values = context["values"]
		self.datavault_print_unauthorized = context["unauthorized"]

	def _check_existing_link(self, fieldname: str, value: str) -> str:
		doctype = get_doctype_for_field(fieldname)
		if not value or not frappe.db.exists(doctype, value):
			frappe.throw(
				_("Select or create a valid {0} record").format(fieldname.replace("_", " ")),
				frappe.ValidationError,
			)
		if not frappe.has_permission(doctype, ptype="read", doc=value):
			frappe.throw(
				_("You do not have access to this {0} record").format(doctype),
				frappe.PermissionError,
			)
		return value

	def _check_restored_link(self, fieldname: str, value: str) -> str:
		doctype = get_doctype_for_field(fieldname)
		if not frappe.db.exists(doctype, value):
			frappe.throw(
				_("Restore the deleted {0} record first; this Entry depends on it.").format(_(doctype)),
				frappe.ValidationError,
			)
		return self._check_existing_link(fieldname, value)

	def _resolve_raw_value(self, fieldname: str, value: str) -> str:
		"""Resolve text as a value, never as an opaque specialized name."""

		from datavault.api.values import resolve_value_for_entry

		result = resolve_value_for_entry(
			get_doctype_for_field(fieldname),
			value,
			# Raw input is value-only for every field.  In particular, a raw
			# password or username equal to an existing document name must not
			# silently select that record.  Existing records require link_name.
			allow_link_name=False,
		)
		return result["name"]

	def _resolve_values_for_save(self) -> None:
		"""Resolve values before Frappe validates Entry Link fields.

		Frappe v16 calls ``_validate_links`` before the controller's ``validate``
		method.  Resolving only in ``validate`` is therefore too late for raw
		text entered into a Link control.  This method is idempotent for the
		current document save.
		"""

		from datavault.api.resolution import (
			api_resolved,
			get_document_grant,
			resolution_complete,
		)

		if resolution_complete(self):
			return

		combination_type = self.get("type")
		if not combination_type or combination_type not in TYPE_FIELDS:
			frappe.throw(_("Select a valid Datavault combination type"), frappe.ValidationError)

		visible = set(get_visible_fields(combination_type))
		for fieldname in VALUE_FIELDS:
			if fieldname not in visible:
				# Never leave stale Link values on an irrelevant field.
				self.set(fieldname, None)

		if self.flags.get("from_restore"):
			# A deleted Entry was stored with its Links. Reading them as raw text
			# would save the password record's internal ID as the password.
			for fieldname in visible:
				value = self.get(fieldname)
				if value not in (None, ""):
					self._check_restored_link(fieldname, value)
			return

		if api_resolved(self):
			# The trusted create/update API has already resolved every visible
			# value.  This state lives in frappe.flags, not in client-doc keys.
			for fieldname in visible:
				value = self.get(fieldname)
				if value not in (None, ""):
					self._check_existing_link(fieldname, value)
			return

		for fieldname in get_visible_fields(combination_type):
			value = self.get(fieldname)
			if value is None or value == "":
				self.set(fieldname, None)
				continue
			if isinstance(value, (dict, list, tuple, set)):
				frappe.throw(
					_("{0} must be a scalar value").format(fieldname.replace("_", " ").title()),
					frappe.ValidationError,
				)

			# A browser grant proves that the server already resolved this exact
			# value.  It does not bypass the final existence/read checks.
			if get_document_grant(self, fieldname, value):
				self._check_existing_link(fieldname, value)
				continue

			# Values loaded from an existing Entry are already Links.  Changed
			# values, including non-password names, default to authoritative raw
			# text.  The browser sends a grant when it intentionally resolves a
			# raw value back to the same stored Link.
			unchanged = not self.is_new() and self.get_db_value(fieldname) == value
			if unchanged:
				self._check_existing_link(fieldname, value)
				continue

			if (
				fieldname == "password"
				and self.is_new()
				and frappe.db.exists(get_doctype_for_field(fieldname), value)
			):
				# ``frappe.copy_doc`` carries the record ID over. Saving it as text
				# would replace the copied password with that ID.
				frappe.throw(
					_(
						"The password is the ID of an existing password record. To copy an Entry in code, "
						"use datavault.api.entries.create_entry with links; otherwise enter the password itself."
					),
					frappe.ValidationError,
				)

			self.set(fieldname, self._resolve_raw_value(fieldname, value))

	def _validate_links(self):
		"""Resolve Datavault values before the native Link validator runs."""

		flags = getattr(self, "flags", None)
		if (flags and flags.get("ignore_links")) or getattr(self, "_action", None) == "cancel":
			return super()._validate_links()

		from datavault.api.resolution import clear_resolution_state, mark_resolution_complete
		from datavault.api.transactions import rollback_to_savepoint

		savepoint = "datavault_entry_link_resolution"
		frappe.db.savepoint(savepoint)
		try:
			self._resolve_values_for_save()
			result = super()._validate_links()
		except Exception as exc:
			clear_resolution_state(self)
			rollback_to_savepoint(savepoint, exc)
			raise
		else:
			mark_resolution_complete(self)
			frappe.db.release_savepoint(savepoint)
			return result

	def validate(self):
		from datavault.api.resolution import clear_resolution_state, mark_resolution_complete
		from datavault.api.transactions import rollback_to_savepoint

		savepoint = "datavault_entry_value_resolution"
		frappe.db.savepoint(savepoint)
		try:
			self._resolve_values_for_save()
			combination_type = self.get("type")
			required = set(get_required_fields(combination_type))
			visible = set(get_visible_fields(combination_type))

			missing = [
				fieldname
				for fieldname in required
				if self.get(fieldname) is None or not str(self.get(fieldname)).strip()
			]
			if missing:
				frappe.throw(
					_("Required values are missing: {0}").format(
						", ".join(field.replace("_", " ") for field in missing)
					),
					frappe.ValidationError,
				)

			# Re-check every final Link, including values returned by a raw-value
			# resolver.  No branch can save an unreadable specialized value.
			for fieldname in visible:
				link = self.get(fieldname)
				if link:
					self._check_existing_link(fieldname, link)
		except Exception as exc:
			clear_resolution_state(self)
			rollback_to_savepoint(savepoint, exc)
			raise
		else:
			mark_resolution_complete(self)
			frappe.db.release_savepoint(savepoint)

	def on_update(self):
		"""Forget how this save was resolved; later changes are resolved again."""

		from datavault.api.resolution import clear_resolution_state

		clear_resolution_state(self)

	def _resolve_link(self, fieldname: str, value: str) -> str:
		"""Compatibility helper for callers that already supply an existing Link.

		There are no internal callers; raw values must use ``_resolve_raw_value``.
		"""

		return self._check_existing_link(fieldname, value)
