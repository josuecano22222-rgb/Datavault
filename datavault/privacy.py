"""Keep Datavault's saved text out of the global search, when a site asks for that.

An Entry is searchable in the awesome bar like any other document, and some installations would
rather it were not: the values it points at are the sensitive part, and a person who can read an
Entry can already search it properly inside Datavault.

The switch is a site configuration key, off unless it is set:

    bench --site <site> set-config datavault_hide_values_from_global_search 1
    bench --site <site> migrate     # applies the posture, and prints nothing when already applied

It is deliberately a `DocType.in_global_search` change rather than a field change: reads through
the API keep their permissions, and turning the key off restores the previous behaviour on the next
migrate.
"""

from __future__ import annotations

import frappe

from datavault.datavault_config import PRIMARY_DOCTYPE, VALUE_FIELDS

CONFIG_KEY = "datavault_hide_values_from_global_search"


def covered_doctypes() -> list[str]:
	"""The Entry and every DocType that stores the value itself."""

	return [PRIMARY_DOCTYPE, *sorted({config[0] for config in VALUE_FIELDS.values()})]


def wanted_posture() -> bool:
	return bool(getattr(frappe.conf, CONFIG_KEY, False))


def apply_global_search_posture() -> dict:
	"""Make every covered DocType's `in_global_search` match the site's configuration."""

	hidden = wanted_posture()
	wanted = 0 if hidden else 1
	changed = []
	for doctype in covered_doctypes():
		try:
			current = frappe.db.get_value("DocType", doctype, "in_global_search")
		except Exception:
			# A DocType this app no longer ships (or one that was never migrated) is not a
			# reason to fail a migrate.
			continue
		if int(current or 0) == wanted:
			continue
		frappe.db.set_value("DocType", doctype, "in_global_search", wanted)
		changed.append({"doctype": doctype, "in_global_search": wanted})
	return {"hidden": hidden, "changed": changed}
