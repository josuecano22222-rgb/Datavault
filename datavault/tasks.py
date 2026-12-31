"""Opt-in scheduled maintenance.

Nothing runs unless the site asks for it, because a scheduled job that deletes records is a
decision rather than a default:

    bench --site <site> set-config datavault_maintenance 1   # report only, in the log
    bench --site <site> set-config datavault_maintenance 2   # report, then delete

The report is what `datavault cleanup` and `datavault purge` print as a dry run, so an operator can
see the numbers in the log for a night before turning deletion on.
"""

from __future__ import annotations

import frappe

from datavault.maintenance import delete_unused_values, purge_deleted_records

CONFIG_KEY = "datavault_maintenance"
UNUSED_VALUE_DAYS = 7
DELETED_RECORD_DAYS = 30


def maintenance_level() -> int:
	try:
		return int(getattr(frappe.conf, CONFIG_KEY, 0) or 0)
	except (TypeError, ValueError):
		return 0


def daily_maintenance() -> dict | None:
	"""Run the two cleanups at the level this site configured, and log what happened."""

	level = maintenance_level()
	if level <= 0:
		return None
	dry_run = level < 2
	report = {
		"week": "daily",
		"dry_run": dry_run,
		"unused_values": delete_unused_values(older_than_days=UNUSED_VALUE_DAYS, dry_run=dry_run),
		"deleted_records": purge_deleted_records(older_than_days=DELETED_RECORD_DAYS, dry_run=dry_run),
	}
	frappe.logger("datavault").info(f"Datavault maintenance: {report}")
	return report
