"""Operator tools for cleaning up and repairing Datavault data.

Run these from the bench host; none of them is reachable over HTTP. Each one only
reports what it would do unless ``dry_run`` is false, and none of them prints a stored
value:

    bench --site <site> execute datavault.maintenance.delete_unused_values
    bench --site <site> execute datavault.maintenance.delete_unused_values \\
        --kwargs "{'dry_run': False}"
"""

from __future__ import annotations

import frappe
from frappe.utils import add_days, cint, now_datetime

from datavault.api.security import is_true
from datavault.datavault_config import PRIMARY_DOCTYPE, VALUE_FIELDS
from datavault.translation import _

_BATCH_SIZE = 200


def _days(value) -> int:
	days = cint(value)
	if days < 1:
		frappe.throw(_("The number of days must be at least 1"), frappe.ValidationError)
	return days


def _commit() -> None:
	# These functions run from the command line and own their transaction. Committing
	# per batch keeps locks short and finished work safe if the command is stopped.
	if not frappe.in_test:
		frappe.db.commit()  # nosemgrep


def _unused_names(fieldname: str, older_than_days: int) -> list[str]:
	doctype = VALUE_FIELDS[fieldname][0]
	value = frappe.qb.DocType(doctype)
	entry = frappe.qb.DocType(PRIMARY_DOCTYPE)
	return (
		frappe.qb.from_(value)
		.left_join(entry)
		.on(entry[fieldname] == value.name)
		.select(value.name)
		.where(entry.name.isnull())
		.where(value.modified < add_days(now_datetime(), -older_than_days))
		.orderby(value.name)
		.run(pluck=True)
	)


def delete_unused_values(older_than_days: int = 7, dry_run: bool = True) -> dict:
	"""Permanently delete value records that no Entry refers to.

	Value records are kept when an Entry is changed or deleted, because other entries
	can share them. ``older_than_days`` protects records that are only just being used.
	Run this while the site is in maintenance mode so that no Entry can start using a
	record while it is being deleted.

	Deleted records are not copied to Deleted Document: that copy would keep the text.
	An Entry that is still in Deleted Document can no longer be restored once its value
	records are gone.
	"""

	older_than_days = _days(older_than_days)
	dry_run = is_true(dry_run)
	report = {}
	for fieldname, (doctype, *_config) in VALUE_FIELDS.items():
		names = _unused_names(fieldname, older_than_days)
		counts = {"unused": len(names), "deleted": 0, "kept_because_linked": 0}
		if not dry_run:
			for start in range(0, len(names), _BATCH_SIZE):
				for name in names[start : start + _BATCH_SIZE]:
					try:
						# Frappe's own link check also covers DocTypes outside Datavault.
						frappe.delete_doc(doctype, name, delete_permanently=True)
						counts["deleted"] += 1
					except frappe.LinkExistsError:
						frappe.clear_last_message()
						counts["kept_because_linked"] += 1
				_commit()
		report[doctype] = counts
	return {"dry_run": dry_run, "older_than_days": older_than_days, "doctypes": report}


def purge_deleted_records(older_than_days: int = 30, dry_run: bool = True) -> dict:
	"""Remove old Deleted Document copies of Datavault records.

	Frappe keeps the full text of a deleted record, including a password, so that it can
	be restored. This ends that possibility for records deleted longer ago than
	``older_than_days`` and leaves the deleted records of every other DocType alone.
	"""

	older_than_days = _days(older_than_days)
	dry_run = is_true(dry_run)
	filters = {
		"deleted_doctype": ["in", [PRIMARY_DOCTYPE, *(config[0] for config in VALUE_FIELDS.values())]],
		"creation": ["<", add_days(now_datetime(), -older_than_days)],
	}
	count = frappe.db.count("Deleted Document", filters)
	if not dry_run:
		frappe.db.delete("Deleted Document", filters)
		_commit()
	return {"dry_run": dry_run, "older_than_days": older_than_days, "records": count}


def _intended_password(name: str) -> str | None:
	"""Follow a password whose text is another record's ID to the original record."""

	seen = {name}
	while True:
		text = frappe.db.get_value("Password Datavault", name, "password")
		if not text or text in seen or not frappe.db.exists("Password Datavault", text):
			return name if len(seen) > 1 else None
		# MariaDB compares names without case; an ID always matches exactly.
		if frappe.db.get_value("Password Datavault", text, "name") != text:
			return name if len(seen) > 1 else None
		name = text
		seen.add(name)


def repair_duplicated_entries(dry_run: bool = True) -> dict:
	"""Reconnect entries whose password was replaced by a password record's ID.

	Older versions did this when an Entry was duplicated, or restored after deletion.
	Password records are not changed; the ones that only hold an ID become unused.
	"""

	from datavault.api.entries import update_entry

	dry_run = is_true(dry_run)
	stored = frappe.qb.DocType("Password Datavault").as_("stored")
	original = frappe.qb.DocType("Password Datavault").as_("original")
	entry = frappe.qb.DocType(PRIMARY_DOCTYPE)
	rows = (
		frappe.qb.from_(entry)
		.join(stored)
		.on(stored.name == entry.password)
		.join(original)
		.on(original.name == stored.password)
		.select(entry.name, entry.password)
		.orderby(entry.name)
		.run()
	)
	entries = []
	for name, current in rows:
		intended = _intended_password(current)
		if not intended:
			continue
		if not dry_run:
			update_entry(name, links={"password": intended})
		entries.append({"entry": name, "password_record": intended})
	if not dry_run:
		_commit()
	return {"dry_run": dry_run, "entries": entries}
