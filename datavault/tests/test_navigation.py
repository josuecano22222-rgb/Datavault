"""Source-only checks for Datavault's native Frappe Desk navigation fixtures."""

from __future__ import annotations

import json
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from datavault import hooks

APP_ROOT = Path(__file__).resolve().parents[1]
MODULE_ROOT = APP_ROOT / "datavault"


def load_json(relative: str):
	return json.loads((APP_ROOT / relative).read_text())


class NavigationFixtureTests(unittest.TestCase):
	def test_apps_screen_icon_and_permission_hook(self):
		self.assertEqual(len(hooks.add_to_apps_screen), 1)
		app = hooks.add_to_apps_screen[0]
		self.assertEqual(app["name"], "datavault")
		workspace = load_json("datavault/workspace/datavault_home/datavault_home.json")
		workspace_slug = workspace["name"].lower().replace(" ", "-")
		self.assertEqual(app["route"], f"/desk/{workspace_slug}")
		self.assertEqual(app["has_permission"], "datavault.api.permission.has_app_permission")
		logo = APP_ROOT / "public" / app["logo"].removeprefix("/assets/datavault/")
		self.assertTrue(logo.is_file())
		ET.parse(logo)
		self.assertTrue((APP_ROOT / "api" / "permission.py").is_file())

	def test_dock_opens_the_current_module_sidebar(self):
		dock = load_json("dock/datavault/datavault.json")
		self.assertEqual(dock["app"], "datavault")
		self.assertEqual(dock["standard"], 1)
		item = dock["items"][0]
		self.assertEqual(item["link_type"], "Sidebar")
		self.assertEqual(item["link_to"], "Datavault")
		sidebar = load_json("datavault/sidebar/datavault/datavault.json")
		self.assertEqual(sidebar["name"], item["link_to"])
		self.assertEqual(sidebar["module"], "Datavault")
		self.assertEqual(sidebar["standard"], 1)

	def test_sidebar_targets_exist(self):
		sidebar = load_json("datavault/sidebar/datavault/datavault.json")
		page_folders = {
			"datavault-console": "datavault_console",
			"datavault-import": "datavault_import",
			"datavault-search": "datavault_search",
		}
		doctype_folders = {
			"Datavault Entry": "datavault_entry",
			"URL Datavault": "url_datavault",
			"Domain Datavault": "domain_datavault",
			"Email Datavault": "email_datavault",
			"Username Datavault": "username_datavault",
			"Phone Datavault": "phone_datavault",
			"Password Datavault": "password_datavault",
			"IP Datavault": "ip_datavault",
			"Unknown Datavault": "unknown_datavault",
		}
		for item in sidebar["items"]:
			if item["type"] != "Link":
				continue
			if item["link_type"] == "Page":
				folder = page_folders[item["link_to"]]
				self.assertTrue((MODULE_ROOT / "page" / folder / f"{folder}.json").is_file())
			elif item["link_type"] == "DocType":
				if item["link_to"] == "Data Import":
					continue  # supplied by Frappe core
				folder = doctype_folders[item["link_to"]]
				self.assertTrue((MODULE_ROOT / "doctype" / folder / f"{folder}.json").is_file())
			elif item["link_type"] == "Workspace":
				self.assertEqual(item["link_to"], "Datavault Home")
			elif item["link_type"] == "Dashboard":
				dashboard = load_json(
					"datavault/datavault_dashboard/datavault_overview/datavault_overview.json"
				)
				self.assertEqual(item["link_to"], dashboard["dashboard_name"])
			elif item["link_type"] == "URL":
				self.assertTrue(item["url"].startswith("/"), item["url"])
			else:
				self.fail(f"Unexpected Sidebar link type: {item['link_type']}")

	def test_workspace_widgets_and_content_references_match(self):
		workspace = load_json("datavault/workspace/datavault_home/datavault_home.json")
		self.assertEqual(workspace["module"], "Datavault")
		self.assertEqual(workspace["standard"], 1)
		self.assertEqual(workspace["public"], 1)
		content = json.loads(workspace["content"])
		self.assertIsInstance(content, list)
		widget_rows = {
			"shortcut": workspace["shortcuts"],
			"chart": workspace["charts"],
			"number_card": workspace["number_cards"],
			"quick_list": workspace["quick_lists"],
			"card": [row for row in workspace["links"] if row["type"] == "Card Break"],
		}
		key_by_kind = {
			"shortcut": "shortcut_name",
			"chart": "chart_name",
			"number_card": "number_card_name",
			"quick_list": "quick_list_name",
			"card": "card_name",
		}
		for block in content:
			kind = block["type"]
			if kind not in widget_rows:
				continue
			name = block["data"][key_by_kind[kind]]
			rows = widget_rows[kind]
			self.assertTrue(
				any(row.get("label") == name or row.get(key_by_kind[kind]) == name for row in rows),
				f"Missing {kind} widget: {name}",
			)
		for row in workspace["links"]:
			if row["type"] == "Link":
				self.assertTrue(row["link_to"])
				self.assertIn(row["link_type"], {"DocType", "Page", "Report", "Dashboard"})
		for row in workspace["shortcuts"]:
			self.assertTrue(row["link_to"])
		for row in workspace["number_cards"]:
			self.assertEqual(row["number_card_name"], row["label"])
		for row in workspace["charts"]:
			self.assertEqual(row["chart_name"], row["label"])

	def test_dashboard_records_are_permission_aware_doctype_charts(self):
		for name in ("datavault_entries", "draft_entries"):
			card = load_json(f"datavault/number_card/{name}/{name}.json")
			self.assertEqual(card["document_type"], "Datavault Entry")
			self.assertEqual(card["function"], "Count")
			self.assertEqual(card["module"], "Datavault")
			for name in ("entries_by_type", "entries_by_naming_series"):
				chart = load_json(f"datavault/dashboard_chart/{name}/{name}.json")
				self.assertEqual(chart["document_type"], "Datavault Entry")
				self.assertEqual(chart["chart_type"], "Group By")
				self.assertEqual(chart["type"], "Donut" if name == "entries_by_type" else "Bar")
				self.assertEqual(chart["group_by_type"], "Count")
				self.assertEqual(chart["module"], "Datavault")

	def test_vue_console_covers_requested_capabilities(self):
		page = load_json("datavault/page/datavault_console/datavault_console.json")
		self.assertEqual(page["module"], "Datavault")
		self.assertEqual(page["standard"], "Yes")
		source = (APP_ROOT / "public" / "js" / "datavault_console" / "DatavaultConsole.vue").read_text()
		for marker in (
			"get_search_metadata",
			"advanced_search",
			"export_search_results",
			"Recent entries",
			"Permission & status",
			"Type mix",
			"Import Excel",
			"specifications",
		):
			self.assertIn(marker, source)
		self.assertTrue((APP_ROOT / "public" / "js" / "datavault_console.bundle.js").is_file())

	def test_vue_import_page_covers_requested_capabilities(self):
		page = load_json("datavault/page/datavault_import/datavault_import.json")
		self.assertEqual(page["module"], "Datavault")
		self.assertEqual(page["standard"], "Yes")
		self.assertEqual([role["role"] for role in page["roles"]], ["System Manager"])
		page_js = (MODULE_ROOT / "page" / "datavault_import" / "datavault_import.js").read_text()
		self.assertIn('frappe.pages["datavault-import"]', page_js)
		self.assertIn("datavault_import.bundle.js", page_js)
		source = (APP_ROOT / "public" / "js" / "datavault_import" / "DatavaultImport.vue").read_text()
		for marker in (
			"import_database_api",
			"get_database_import_status",
			"list_database_import_jobs",
			"pause_database_import",
			"resume_database_import",
			"cancel_database_import",
			"retry_failed_database_import",
			"set_database_import_pacing",
			"Elapsed",
			"Time left",
			"Speed",
			"Rows per second",
			"Dry run",
			"Failed rows",
		):
			self.assertIn(marker, source)
		# The page polls, so the numbers and the clock move on their own.
		self.assertIn("setInterval", source)
		self.assertIn("POLL_MS", source)
		self.assertTrue((APP_ROOT / "public" / "js" / "datavault_import.bundle.js").is_file())
		model = (APP_ROOT / "public" / "js" / "datavault_import" / "progress_model.js").read_text()
		for export in ("progressView", "liveElapsed", "controlsFor", "formatClock"):
			self.assertIn(f"export function {export}", model)


if __name__ == "__main__":
	unittest.main()
