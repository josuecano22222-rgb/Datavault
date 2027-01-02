"""`bench datavault …` — the operator's entry points, without dotted paths.

    bench --site <site> datavault status            # the same report verify_install prints
    bench --site <site> datavault status --json     # … as JSON, for a deploy script
    bench --site <site> datavault cleanup           # dry run: unused value records
    bench --site <site> datavault cleanup --apply   # delete them
    bench --site <site> datavault purge             # dry run: old Deleted Document copies
    bench --site <site> datavault purge --apply     # delete them

Each command connects to the site itself and always destroys the connection, so `bench` invocation
semantics stay Frappe's rather than this app's. The functions they call live in `checks` and
`maintenance`, which are the tested parts; these wrappers only parse arguments and print.
"""

from __future__ import annotations

import json

import click
from frappe.commands import get_site, pass_context


def _connect(context):
	"""A connected site, or a usage error naming the missing `--site`."""

	import frappe

	site = get_site(context)
	frappe.init(site=site)
	frappe.connect()
	return frappe, site


@click.group("datavault", help="Datavault operator commands.")
def datavault():
	"""Report what this site is missing, and clean up without reaching over HTTP."""


@datavault.command("status")
@click.option("--json", "as_json", is_flag=True, help="Print the report as JSON.")
@pass_context
def status(context, as_json=False):
	"""Say whether this site has everything the app ships. Exit code 1 when it does not."""

	from datavault.checks import verify_install

	frappe, _site = _connect(context)
	try:
		report = verify_install()
		if as_json:
			click.echo(json.dumps(report, indent=2, default=str))
	finally:
		frappe.destroy()
	if not report["ok"]:
		raise SystemExit(1)


@datavault.command("cleanup")
@click.option("--older-than-days", default=7, show_default=True, type=int)
@click.option("--apply", "apply_changes", is_flag=True, help="Delete; without it this is a dry run.")
@pass_context
def cleanup(context, older_than_days=7, apply_changes=False):
	"""Delete value records no Entry refers to. A dry run unless --apply is given."""

	from datavault.maintenance import delete_unused_values

	frappe, _site = _connect(context)
	try:
		report = delete_unused_values(older_than_days=older_than_days, dry_run=not apply_changes)
		click.echo(json.dumps(report, indent=2, default=str))
	finally:
		frappe.destroy()


@datavault.command("purge")
@click.option("--older-than-days", default=30, show_default=True, type=int)
@click.option("--apply", "apply_changes", is_flag=True, help="Delete; without it this is a dry run.")
@pass_context
def purge(context, older_than_days=30, apply_changes=False):
	"""Delete old Deleted Document copies of Datavault records. A dry run unless --apply."""

	from datavault.maintenance import purge_deleted_records

	frappe, _site = _connect(context)
	try:
		report = purge_deleted_records(older_than_days=older_than_days, dry_run=not apply_changes)
		click.echo(json.dumps(report, indent=2, default=str))
	finally:
		frappe.destroy()


commands = [datavault]
