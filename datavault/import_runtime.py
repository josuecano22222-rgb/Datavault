"""Frappe Data Import runtime with Datavault's lossless CSV cell handling.

Frappe's provider API owns row mapping, preview, skipping, logging, and document
creation.  This module only replaces the importer factory for Datavault Entry
so its CSV reader does not strip password whitespace.  Other DocTypes retain
Frappe's native classes and endpoint behavior.
"""

from __future__ import annotations

import os
from typing import Any

import frappe
from frappe.core.doctype.data_import.data_import import DataImport as NativeDataImport
from frappe.core.doctype.data_import.importer import UPSERT, Importer, ImportFile
from frappe.utils import cint

from datavault.datavault_config import PRIMARY_DOCTYPE
from datavault.import_utils import normalize_spreadsheet_cell, read_csv_rows


class DatavaultImportFile(ImportFile):
	"""Use Frappe's parser with Datavault's lossless cell boundaries."""

	def read_file(self, file_path: str):
		"""Read local console imports as bytes instead of locale-decoded text.

		Frappe v16's console branch calls ``frappe.read_file`` without binary
		mode.  That is suitable for CSV text but corrupts or rejects XLS/XLSX
		containers.  Reading local files as bytes also lets the CSV adapter use
		Frappe's encoding list without changing any cell whitespace.
		"""

		if self.console and os.path.isfile(file_path):
			# Console only: the path is typed by an operator who already has a shell.
			with open(file_path, "rb") as file:  # nosemgrep
				content = file.read()
			return content, os.path.splitext(file_path)[1][1:]
		return super().read_file(file_path)

	def read_content(self, content: Any, extension: str) -> list[list[Any]]:
		if extension not in {"csv", "xlsx", "xls"}:
			return super().read_content(content, extension)
		if extension in {"xlsx", "xls"}:
			rows = super().read_content(content, extension)
			return [[normalize_spreadsheet_cell(value) for value in row] for row in rows]

		delimiter = None
		if cint(self.custom_delimiters) and self.delimiter_options:
			options = self.delimiter_options.strip()
			if len(options) == 1:
				delimiter = options
		return read_csv_rows(
			content,
			use_sniffer=self.use_sniffer,
			delimiter=delimiter,
			delimiter_options=self.delimiter_options,
		)


class DatavaultImporter(Importer):
	"""Native importer with a Datavault-specific ImportFile implementation."""

	def __init__(
		self,
		doctype,
		data_import=None,
		file_path=None,
		import_type=None,
		console=False,
		use_sniffer=False,
	):
		# This mirrors Frappe v16's constructor, changing only ImportFile.  Keep
		# the framework's template options and delimiter settings intact.
		self.doctype = doctype
		self.console = console
		self.use_sniffer = use_sniffer
		self.blocked_by_warnings = False
		self.data_import = data_import
		if not self.data_import:
			self.data_import = frappe.get_doc(doctype="Data Import")
			if import_type:
				self.data_import.import_type = import_type

		self.template_options = frappe.parse_json(self.data_import.template_options or "{}")
		self.import_type = self.data_import.import_type
		self.import_file = DatavaultImportFile(
			doctype,
			file_path or getattr(self.data_import, "google_sheets_url", None) or self.data_import.import_file,
			self.template_options,
			self.import_type,
			data_import_name=self.data_import.name,
			reference_doctype=doctype,
			console=self.console,
			use_sniffer=self.use_sniffer,
			custom_delimiters=getattr(self.data_import, "custom_delimiters", False),
			delimiter_options=getattr(self.data_import, "delimiter_options", None),
			tree_parent_overrides=self.data_import.get("tree_parent_overrides"),
		)


class DatavaultDataImport(NativeDataImport):
	"""Override only Datavault Entry's importer; delegate all other DocTypes."""

	def get_importer(self):
		if self.reference_doctype == PRIMARY_DOCTYPE:
			return DatavaultImporter(
				self.reference_doctype,
				data_import=self,
				use_sniffer=getattr(self, "use_csv_sniffer", False),
			)
		return super().get_importer()


def _native_import_file():
	# Import the original function directly.  Frappe applies override hooks in
	# its HTTP handler; calling this module's function directly avoids recursion.
	from frappe.core.doctype.data_import import data_import as native

	return native.import_file


def import_file(
	doctype: str,
	file_path: str,
	import_type: str,
	submit_after_import: bool = False,
	console: bool = False,
):
	"""Delegate non-Datavault imports and use the lossless Entry importer."""

	if doctype != PRIMARY_DOCTYPE:
		return _native_import_file()(
			doctype=doctype,
			file_path=file_path,
			import_type=import_type,
			submit_after_import=submit_after_import,
			console=console,
		)

	data_import = frappe.new_doc("Data Import")
	data_import.reference_doctype = doctype
	data_import.import_file = file_path
	data_import.submit_after_import = submit_after_import
	import_type_lower = import_type.lower()
	if import_type_lower == "insert":
		data_import.import_type = "Insert New Records"
	elif import_type_lower == "upsert":
		data_import.import_type = UPSERT
	else:
		data_import.import_type = "Update Existing Records"

	frappe.set_user_lang(frappe.session.user)
	importer = DatavaultImporter(
		doctype=doctype,
		file_path=file_path,
		data_import=data_import,
		console=console,
	)
	data_import.set_payload_count(importer)
	importer.import_data()


__all__ = [
	"DatavaultDataImport",
	"DatavaultImportFile",
	"DatavaultImporter",
	"import_file",
]
