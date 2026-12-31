"""The ledger row: one database file in the import folder, and what happened to it.

The row is written by `datavault.import_ledger` — created on the first scan, updated when the
file's fingerprint moves, when it is claimed for import, and when the import reports back. The
controller is deliberately empty: the rules live in one place, beside the scan they reconcile
with, and a second place that could refuse a write would only be a second way to be wrong.
"""

from frappe.model.document import Document


class DatavaultImportArtifact(Document):
	pass
