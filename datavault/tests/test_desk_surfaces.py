"""Tests for the Desk surfaces this app ships: workspace, cards, charts, sidebar, Studio.

No Frappe and no bench. Every surface here is a JSON document that Frappe loads by name, so
the failure modes are the dull ones: a shortcut pointing at a page somebody renamed, a chart
grouping by a column that no longer exists, a dashboard linking a number card that was never
written. Those are cheap to check from the files and expensive to find on a site, so they are
checked here — including the Studio app, whose pages `bench migrate` imports and `bench build`
bundles.
"""

from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parent.parent
PACKAGE = APP / "datavault"
WORKSPACE = PACKAGE / "workspace" / "datavault_home" / "datavault_home.json"
SIDEBAR = PACKAGE / "sidebar" / "datavault" / "datavault.json"
STUDIO = APP.parent / "studio"  # get_app_source_path(app, "studio")

# DocTypes and pages this app targets but does not own.
EXTERNAL_DOCTYPES = {"Data Import", "DocType", "Report", "Dashboard"}
STANDARD_COLUMNS = {
	"name",
	"creation",
	"modified",
	"owner",
	"modified_by",
	"docstatus",
	"idx",
	"_user_tags",
	"_comments",
	"_assign",
	"_liked_by",
}
# The built-in Studio components the v16.60 guide lists, plus the ones older exports use.
BUILT_IN_COMPONENTS = {
	"div",
	"container",
	"Repeater",
	"Divider",
	"TextBlock",
	"Icon",
	"Badge",
	"Avatar",
	"Alert",
	"Progress",
	"NumberCard",
	"ImageView",
	"Tooltip",
	"Spinner",
	"ErrorMessage",
	"HTML",
	"FormControl",
	"TextInput",
	"Textarea",
	"Select",
	"MultiSelect",
	"Combobox",
	"Duration",
	"DatePicker",
	"TimePicker",
	"DateTimePicker",
	"DateRangePicker",
	"Checkbox",
	"Switch",
	"Rating",
	"Slider",
	"Password",
	"TextEditor",
	"FileUploader",
	"RadioGroup",
	"Radio",
	"FormLabel",
	"Link",
	"Phone",
	"TableMultiSelect",
	"Grid",
	"FormLayout",
	"Button",
	"Dropdown",
	"ContextMenu",
	"Dialog",
	"Popover",
	"Sidebar",
	"SidebarHeader",
	"SidebarLabel",
	"SidebarItem",
	"SidebarCard",
	"SidebarCollapseToggle",
	"SidebarRail",
	"SidebarRailItem",
	"Breadcrumbs",
	"Tabs",
	"TabButtons",
	"Header",
	"List",
	"ListHeader",
	"ListHeaderCell",
	"ListHeaderCellSort",
	"ListRows",
	"ListRow",
	"ListCell",
	"ListGroup",
	"Tree",
	"Calendar",
	"ListView",
	"ListViewShell",
	"Filter",
	"QuickFilter",
	"SortBy",
	"ColumnSettings",
	"ActivityTimeline",
	"CommentItem",
	"CommentComposer",
	"EmailItem",
	"EmailComposer",
	"NotificationPanel",
	"NotificationItem",
	"AttachmentsList",
	"FileUploadDialog",
	"UploadTray",
	"BarChart",
	"LineChart",
	"AreaChart",
	"DonutChart",
	"FunnelChart",
	"HeatmapChart",
	"ScatterChart",
	"SankeyChart",
}
# Values a binding may read without a resource or a page variable behind it.
SCOPE_NAMES = {
	"dataItem",
	"dataIndex",
	"item",
	"index",
	"value",
	"boot",
	"route",
	"router",
	"eventArgs",
	"t",
}
BINDING = re.compile(r"\{\{\s*([A-Za-z_$][\w$]*)")


def load(path):
	return json.loads(Path(path).read_text())


def doctype_files():
	return sorted((PACKAGE / "doctype").glob("*/*.json"))


def doctypes():
	"""Every DocType this app ships, by name."""
	found = {}
	for path in doctype_files():
		doc = load(path)
		if doc.get("doctype") == "DocType":
			found[doc["name"]] = doc
	return found


def docfields(doctype):
	"""The columns a DocType defines. `docstatus` and friends are not among them."""
	return {field["fieldname"] for field in doctypes()[doctype].get("fields", [])}


def fieldnames(doctype):
	return docfields(doctype) | STANDARD_COLUMNS


def pages():
	"""Every Desk page this app ships, by page name."""
	found = {}
	for path in sorted((PACKAGE / "page").glob("*/*.json")):
		doc = load(path)
		found[doc["page_name"]] = doc
	return found


def number_cards():
	return {
		doc["name"]: doc
		for doc in (load(path) for path in sorted((PACKAGE / "number_card").glob("*/*.json")))
	}


def dashboard_charts():
	return {
		doc["name"]: doc
		for doc in (load(path) for path in sorted((PACKAGE / "dashboard_chart").glob("*/*.json")))
	}


def dashboards():
	return {
		doc["dashboard_name"]: doc
		for doc in (load(path) for path in sorted((PACKAGE / "datavault_dashboard").glob("*/*.json")))
	}


def known_doctype(name):
	return name in doctypes() or name in EXTERNAL_DOCTYPES


class WorkspaceTests(unittest.TestCase):
	def setUp(self):
		self.workspace = load(WORKSPACE)

	def test_the_workspace_loads_as_a_public_standard_workspace(self):
		self.assertEqual(self.workspace["doctype"], "Workspace")
		self.assertEqual(self.workspace["module"], "Datavault")
		self.assertEqual(self.workspace["standard"], 1)
		self.assertEqual(self.workspace["public"], 1)
		self.assertTrue(self.workspace["roles"], "a public workspace still names who sees it")

	def test_every_shortcut_points_at_something_that_exists(self):
		for shortcut in self.workspace["shortcuts"]:
			with self.subTest(shortcut=shortcut["label"]):
				target = shortcut["link_to"]
				if shortcut["type"] == "DocType":
					self.assertTrue(known_doctype(target), target)
					self.assertIn(shortcut.get("doc_view"), {"List", "New", "Report Builder", "Tree"})
				elif shortcut["type"] == "Page":
					self.assertIn(target, pages())
					self.assertNotIn("doc_view", shortcut)
				elif shortcut["type"] == "Dashboard":
					self.assertIn(target, dashboards())
				else:
					self.fail(f"unknown shortcut type {shortcut['type']}")

	def test_shortcut_counts_filter_a_column_that_exists(self):
		for shortcut in self.workspace["shortcuts"]:
			raw = shortcut.get("stats_filter")
			if not raw:
				continue
			with self.subTest(shortcut=shortcut["label"]):
				filters = json.loads(raw)
				self.assertIsInstance(filters, list)
				for doctype, field, operator, value in filters:
					self.assertTrue(known_doctype(doctype), doctype)
					self.assertIn(field, fieldnames(doctype))
					self.assertIn(operator, {"=", "!=", ">", "<", ">=", "<=", "in", "not in", "like"})
					self.assertIsNotNone(value)

	def test_no_two_shortcuts_share_a_label_or_a_target(self):
		labels = [shortcut["label"] for shortcut in self.workspace["shortcuts"]]
		self.assertEqual(len(labels), len(set(labels)))
		# One DocType may hold several views (new, list, a filtered list), never the same one twice.
		views = [
			(
				shortcut["type"],
				shortcut["link_to"],
				shortcut.get("doc_view"),
				shortcut.get("stats_filter"),
			)
			for shortcut in self.workspace["shortcuts"]
		]
		self.assertEqual(len(views), len(set(views)))

	def test_every_page_doctype_and_dashboard_has_a_shortcut_or_a_link(self):
		"""The whole point of the workspace: nothing this app ships is more than one click away."""
		shortcuts = {shortcut["link_to"] for shortcut in self.workspace["shortcuts"]}
		links = {link.get("link_to") for link in self.workspace["links"] if link.get("link_to")}
		reachable = shortcuts | links
		for name in pages():
			with self.subTest(page=name):
				self.assertIn(name, reachable)
		for name in doctypes():
			with self.subTest(doctype=name):
				self.assertIn(name, reachable)
		for name in dashboards():
			with self.subTest(dashboard=name):
				self.assertIn(name, reachable)

	def test_the_first_paint_asks_for_six_counts_and_four_charts(self):
		"""PERF-002: every number card is a permission-checked count on a cold cache.

		The workspace is one document, but each card is a separate `frappe.client.get_count`
		and each chart a separate data call. Adding a seventh card is a deliberate cost, so it
		has to change this test as well as the fixture.
		"""

		self.assertEqual(len(self.workspace["number_cards"]), 6)
		self.assertEqual(len(self.workspace["charts"]), 4)
		self.assertLessEqual(len(self.workspace["shortcuts"]), 20)
		self.assertLessEqual(len(self.workspace["links"]), 20)

	def test_content_blocks_reference_widgets_the_workspace_declares(self):
		blocks = json.loads(self.workspace["content"])
		declared = {
			"shortcut": {shortcut["label"] for shortcut in self.workspace["shortcuts"]},
			"number_card": {card["number_card_name"] for card in self.workspace["number_cards"]},
			"chart": {chart["chart_name"] for chart in self.workspace["charts"]},
			"card": {link["label"] for link in self.workspace["links"] if link["type"] == "Card Break"},
			"quick_list": {quick["label"] for quick in self.workspace["quick_lists"]},
		}
		keys = {
			"shortcut": "shortcut_name",
			"number_card": "number_card_name",
			"chart": "chart_name",
			"card": "card_name",
			"quick_list": "quick_list_name",
		}
		seen = set()
		for block in blocks:
			with self.subTest(block=block["id"]):
				self.assertNotIn(block["id"], seen)
				seen.add(block["id"])
				self.assertIn(block["data"]["col"], {3, 4, 6, 12})
				if block["type"] in keys:
					self.assertIn(block["data"][keys[block["type"]]], declared[block["type"]])
		for kind, names in declared.items():
			placed = {block["data"][keys[kind]] for block in blocks if block["type"] == kind and kind in keys}
			if kind in keys:
				self.assertEqual(names, placed, f"a declared {kind} is not on the page")

	def test_every_declared_widget_file_exists_with_this_module(self):
		for name in (card["number_card_name"] for card in self.workspace["number_cards"]):
			self.assertIn(name, number_cards())
		for name in (chart["chart_name"] for chart in self.workspace["charts"]):
			self.assertIn(name, dashboard_charts())
		for name, card in number_cards().items():
			self.assertEqual(card["module"], "Datavault", name)
			self.assertEqual(card["is_standard"], 1, name)
			self.assertTrue(known_doctype(card["document_type"]), name)
		for name, chart in dashboard_charts().items():
			self.assertEqual(chart["module"], "Datavault", name)
			self.assertEqual(chart["is_standard"], 1, name)
			self.assertTrue(known_doctype(chart["document_type"]), name)

	def test_quick_lists_filter_a_column_that_exists(self):
		for quick in self.workspace["quick_lists"]:
			with self.subTest(quick_list=quick["label"]):
				self.assertTrue(known_doctype(quick["document_type"]))
				filters = json.loads(quick["quick_list_filter"] or "{}")
				self.assertIsInstance(filters, dict)
				for field in filters:
					self.assertIn(field, fieldnames(quick["document_type"]))


class ChartAndCardTests(unittest.TestCase):
	def test_a_group_by_chart_groups_by_a_column_that_exists(self):
		"""`get` reads the column's fieldtype, so a group-by column has to be a DocType field.

		`docstatus` is a real column and still not allowed: the chart crashes on it.
		"""
		for name, chart in dashboard_charts().items():
			if chart["chart_type"] != "Group By":
				continue
			with self.subTest(chart=name):
				self.assertIn(chart["group_by_based_on"], docfields(chart["document_type"]))
				self.assertIn(chart["group_by_type"], {"Count", "Sum", "Average"})

	def test_a_timeseries_chart_has_a_date_column_and_an_interval(self):
		for name, chart in dashboard_charts().items():
			if not chart.get("timeseries"):
				continue
			with self.subTest(chart=name):
				# A timeseries may count over a standard column such as `creation`.
				self.assertIn(chart["based_on"], fieldnames(chart["document_type"]))
				self.assertIn(chart["timespan"], {"Last Year", "Last Quarter", "Last Month", "Last Week"})
				self.assertIn(chart["time_interval"], {"Yearly", "Quarterly", "Monthly", "Weekly", "Daily"})

	def test_a_number_card_counts_a_doctype_that_exists(self):
		for name, card in number_cards().items():
			with self.subTest(card=name):
				self.assertEqual(card["type"], "Document Type")
				self.assertTrue(known_doctype(card["document_type"]))
				for doctype, field, _operator, _value in json.loads(card["filters_json"]):
					self.assertTrue(known_doctype(doctype))
					self.assertIn(field, fieldnames(doctype))

	def test_the_dashboard_links_only_assets_that_exist(self):
		for name, dashboard in dashboards().items():
			with self.subTest(dashboard=name):
				self.assertEqual(dashboard["module"], "Datavault")
				self.assertEqual(dashboard["is_standard"], 1)
				for row in dashboard["charts"]:
					self.assertIn(row["chart"], dashboard_charts())
					self.assertIn(row.get("width", "Half"), {"Half", "Full"})
				for row in dashboard["cards"]:
					self.assertIn(row["card"], number_cards())


class SidebarTests(unittest.TestCase):
	def test_every_link_resolves(self):
		sidebar = load(SIDEBAR)
		self.workspace_label = load(WORKSPACE)["label"]
		self.assertEqual(sidebar["app"], "datavault")
		for item in sidebar["items"]:
			if item["type"] != "Link":
				continue
			with self.subTest(item=item["label"]):
				link_type = item["link_type"]
				if link_type == "DocType":
					self.assertTrue(known_doctype(item["link_to"]))
				elif link_type == "Page":
					self.assertIn(item["link_to"], pages())
				elif link_type == "Dashboard":
					self.assertIn(item["link_to"], dashboards())
				elif link_type == "Workspace":
					self.assertEqual(item["link_to"], self.workspace_label)
				elif link_type == "URL":
					self.assertTrue(item["url"].startswith("/"))
				else:
					self.fail(f"unexpected link type {link_type}")

	def test_route_options_filter_a_column_that_exists(self):
		for item in load(SIDEBAR)["items"]:
			if not item.get("route_options"):
				continue
			with self.subTest(item=item["label"]):
				self.assertEqual(item["link_type"], "DocType")
				options = json.loads(item["route_options"])
				self.assertIsInstance(options, dict)
				for field in options:
					self.assertIn(field, fieldnames(item["link_to"]))


class StudioTests(unittest.TestCase):
	"""The exported Studio app: `after_migrate` imports it, `after_app_build` bundles it."""

	def app_folders(self):
		return sorted(path for path in STUDIO.glob("*") if (path / f"{path.name}.json").is_file())

	def apps(self):
		return {folder.name: load(folder / f"{folder.name}.json") for folder in self.app_folders()}

	def studio_pages(self, folder):
		found = {}
		for path in sorted((folder / "studio_page").glob("*/*.json")):
			doc = load(path)
			self.assertEqual(path.stem, path.parent.name, "folder and file name follow the title")
			found[doc["page_name"]] = doc
		return found

	def test_this_app_ships_at_least_one_standard_studio_app(self):
		self.assertTrue(self.app_folders(), "no exported Studio app under studio/")
		for name, app in self.apps().items():
			with self.subTest(app=name):
				self.assertEqual(app["doctype"], "Studio App")
				self.assertEqual(app["name"], name)
				self.assertEqual(app["app_name"], name)
				self.assertEqual(app["frappe_app"], "datavault", "a standard app names its Frappe app")
				self.assertEqual(app["is_standard"], 1)
				self.assertTrue(app["app_title"])
				self.assertTrue(re.fullmatch(r"[a-z0-9-]+", app["route"]), app["route"])

	def test_each_app_home_is_one_of_its_pages(self):
		for name, app in self.apps().items():
			with self.subTest(app=name):
				pages_found = self.studio_pages(STUDIO / name)
				self.assertIn(app["app_home"], pages_found)
				for page in pages_found.values():
					self.assertEqual(page["studio_app"], name)
					self.assertEqual(page["frappe_app"], "datavault")
					self.assertEqual(page["is_standard"], 1)
					self.assertEqual(page["published"], 1)

	def test_page_names_and_routes_are_unique_and_lead_with_a_slash(self):
		app_routes = set()
		page_names = set()
		for name, app in self.apps().items():
			self.assertNotIn(app["route"], app_routes)
			app_routes.add(app["route"])
			for page in self.studio_pages(STUDIO / name).values():
				with self.subTest(page=page["page_title"]):
					self.assertRegex(page["page_name"], r"^page-[0-9a-z]+$")
					self.assertTrue(page["page_name"].startswith("page-"))
					self.assertNotIn(page["page_name"], page_names, "a page id is a docname")
					page_names.add(page["page_name"])
					self.assertTrue(page["route"].startswith("/"), page["route"])
					self.assertNotEqual(page["route"].strip("/"), app["route"], "the app route is taken")
					self.assertTrue(page["page_title"])

	def test_resources_and_bindings_agree(self):
		for name in self.apps():
			for page in self.studio_pages(STUDIO / name).values():
				with self.subTest(page=page["page_title"]):
					available = {row["resource_name"] for row in page["resources"]}
					available |= {row["variable_name"] for row in page.get("variables") or []}
					self.assertEqual(
						len(available), len(page["resources"]) + len(page.get("variables") or [])
					)
					for resource in page["resources"]:
						self.assertIn(
							resource["resource_type"], {"Document", "Document List", "API Resource"}
						)
						if resource["resource_type"] == "API Resource":
							self.assertTrue(resource["url"])
							self.assertIn(resource["method"], {"GET", "POST", "PUT", "DELETE"})
							json.loads(resource["params"] or "{}")
					for match in BINDING.finditer(json.dumps(page["blocks"])):
						root = match.group(1)
						self.assertTrue(
							root in available or root in SCOPE_NAMES,
							f"{page['page_title']} binds {root!r}, which is no resource or variable",
						)

	def test_api_resources_point_at_methods_this_app_ships(self):
		sources = "\n".join(path.read_text() for path in APP.glob("**/*.py"))
		for name in self.apps():
			for page in self.studio_pages(STUDIO / name).values():
				for resource in page["resources"]:
					url = resource["url"]
					if not url.startswith("datavault."):
						self.assertTrue(url.startswith("frappe."), url)
						continue
					method = url.rsplit(".", 1)[-1]
					with self.subTest(url=url):
						self.assertIn(f"def {method}(", sources, f"{url} is not a function here")

	def test_blocks_use_known_components_with_unique_ids(self):
		for name in self.apps():
			for page in self.studio_pages(STUDIO / name).values():
				self.assertIsInstance(page["blocks"], list)
				self.assertTrue(page["blocks"], "a published page has blocks")
				ids = set()

				def walk(node):
					with self.subTest(page=page["page_title"], component=node.get("componentName")):
						self.assertIn(node["componentName"], BUILT_IN_COMPONENTS)
						self.assertTrue(node.get("componentId"), "every block carries an id")
						self.assertNotIn(node["componentId"], ids, "ids are unique within a page")
						ids.add(node["componentId"])
						props = node.get("componentProps") or {}
						if node["componentName"] == "Icon":
							self.assertTrue(props.get("icon", "").startswith("lucide-"))
						if node["componentName"] == "div":
							self.assertEqual(node.get("originalElement"), "div")
						for event in (node.get("componentEvents") or {}).values():
							self.assertEqual(event["action"], "Run Script")
							self.assertIn("event", event)
							self.assertTrue(event.get("script"))
						for child in node.get("children") or []:
							walk(child)
						for slot in (node.get("componentSlots") or {}).values():
							for child in slot.get("slotContent") or []:
								walk(child)

				for node in page["blocks"]:
					walk(node)

	def test_pages_reach_the_desk_through_a_url_not_a_router_push(self):
		"""The Studio router knows its own pages; a Desk route has to leave the router."""
		for name in self.apps():
			for page in self.studio_pages(STUDIO / name).values():
				text = json.dumps(page["blocks"])
				for target in re.findall(r'window\.location\.href = "([^"]+)"', text):
					with self.subTest(target=target):
						self.assertTrue(target.startswith("/app/"), target)
						self.assertFalse(target.endswith("/"))


if __name__ == "__main__":
	unittest.main()
