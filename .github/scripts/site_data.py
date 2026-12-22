"""Create and compare site data for lifecycle.sh, with any version of Datavault.

Run with the bench's Python from its ``sites`` directory:

    python site_data.py create|snapshot|compare|removed <site> [snapshot file]

The snapshot reads every column of every Datavault table, so anything that an upgrade,
backup, or restore changes makes the comparison fail.
"""

import json
import sys

import frappe

TEXTS = (
	"plain",
	"مرحبا بالعالم ١٢٣",
	"日本語 😀",
	"e\u0301 decomposed",
	"  spaces around  ",
	"back\\slash \\n \\\\ %s 100% _",
	"quote ' double \" back ` ; -- $1",
	"tab\tand 1.10",
	"NULL",
)


def datavault_doctypes() -> list[str]:
	return frappe.get_all("DocType", {"module": "Datavault"}, pluck="name", order_by="name asc")


def create() -> None:
	from datavault.api.entries import create_entry

	for index, text in enumerate(TEXTS):
		create_entry(
			data={"type": "USERNAME_PASSWORD"},
			values={"username": f"user {index} {text}", "password": f"secret {index} {text}"},
		)
		create_entry(
			data={"type": "EMAIL_PASSWORD"},
			values={"email_address": f"User{index}@Example.test", "password": f"shared {index % 3}"},
		)
	frappe.db.commit()  # nosemgrep


def snapshot() -> dict:
	result = {}
	for doctype in datavault_doctypes():
		rows = frappe.get_all(doctype, fields=["*"], order_by="creation asc", limit_page_length=0)
		result[doctype] = {row["name"]: {key: str(value) for key, value in row.items()} for row in rows}
	if not result.get("Datavault Entry"):
		sys.exit("The site has no entries, so there is nothing to compare")
	return result


def main() -> None:
	command, site = sys.argv[1:3]
	frappe.init(site)
	frappe.connect()
	frappe.set_user("Administrator")  # nosemgrep
	if command == "create":
		create()
	elif command == "snapshot":
		with open(sys.argv[3], "w", encoding="utf-8") as file:  # nosemgrep
			json.dump(snapshot(), file)
	elif command == "compare":
		with open(sys.argv[3], encoding="utf-8") as file:  # nosemgrep
			before = json.load(file)
		after = snapshot()
		changed = [
			f"{doctype}: {len(before[doctype])} records before, {len(after.get(doctype, ()))} after"
			for doctype in before
			if before[doctype] != after.get(doctype)
		]
		if changed:
			sys.exit("Data changed. " + "; ".join(changed))
		print({doctype: len(rows) for doctype, rows in after.items()})
	elif command == "removed":
		left = [table for table in frappe.db.get_tables(cached=False) if "Datavault" in table]
		left += datavault_doctypes()
		if left or "datavault" in frappe.get_installed_apps():
			sys.exit(f"Still present after uninstalling: {left}")
	else:
		sys.exit(f"Unknown command {command}")
	frappe.destroy()


if __name__ == "__main__":
	main()
