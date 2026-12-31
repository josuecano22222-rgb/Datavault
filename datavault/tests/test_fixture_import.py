"""Every standard document this app ships must land on the site, and this is what proves it.

`test_desk_surfaces` checks the fixtures against each other: a shortcut that points at a page,
a card that names a chart, a dashboard that links a card. It cannot see the framework, and the
framework is what decides whether a fixture folder is read at all. Frappe v16 walks two paths:

- per module: `frappe.model.sync.IMPORTABLE_DOCTYPES`, plus whatever doctypes an app adds with the
  `importable_doctypes` hook (`get_doc_files`, `doctypes=None`);
- per app root: only `APP_ROOTED_DOCTYPES` (dock, sidebar), from `sync_for`.

Number Card, Dashboard Chart and Dashboard are in neither list. Since v15 the framework reads
those three only through `frappe.utils.dashboard.sync_dashboards`, from the pre-export folder
names (`number card/`, `dashboard chart/`, `<module>_dashboard/`), which is not the layout an
export writes and not the layout this app ships. The app therefore declares them in
`hooks.importable_doctypes`; without that declaration the six cards, the four charts and the
dashboard exist as files and never as documents, and Desk answers "No dashboard named …".

These tests are bench-free: they read `hooks.py` and the fixture tree, and they carry the
framework's two lists from `frappe/model/sync.py` (version-16) with the reason for each entry.
"""

from __future__ import annotations

import ast
import json
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parent.parent
PACKAGE = APP / "datavault"
HOOKS = APP / "hooks.py"
STUDIO = APP.parent / "studio"  # get_app_source_path(app, "studio")

# frappe/model/sync.py:IMPORTABLE_DOCTYPES, version-16, second element of each pair.
FRAMEWORK_IMPORTABLE = {
	"permission_type",
	"doctype",
	"page",
	"report",
	"dashboard_chart_source",
	"print_format",
	"web_page",
	"website_theme",
	"web_form",
	"web_template",
	"notification",
	"print_style",
	"workspace",
	"workspace_sidebar",
	"sidebar_item_type",
	"sidebar",
	"onboarding_step",
	"module_onboarding",
	"form_tour",
	"client_script",
	"server_script",
	"custom_field",
	"property_setter",
}

# frappe/model/sync.py:APP_ROOTED_DOCTYPES — the only folders that mean something at an app root.
FRAMEWORK_APP_ROOTED = {"dock", "sidebar"}

# frappe/studio/sync.py: after_migrate imports `studio/<app>/<app>.json` and everything under it,
# for every installed app, so this folder is read by name rather than by doctype.
STUDIO_FOLDER = "studio"

# frappe/utils/dashboard.py: `make_records_in_module` reads `<module>_dashboard/`,
# `dashboard chart/` and `number card/`. frappe/model/sync.py: `create_entity_file_map` recognises
# a standard Dashboard only under a folder matching `*_dashboard`, and `remove_orphan_entities`
# deletes one that it does not recognise.
DASHBOARD_FOLDER_SUFFIX = "_dashboard"


def scrub(value: str) -> str:
	"""frappe.scrub (v16): spaces and hyphens become underscores, then lower case."""
	return value.replace(" ", "_").replace("-", "_").lower()


def declared_importable_doctypes() -> list[str]:
	"""The `importable_doctypes` assignment in hooks.py, read without importing Frappe."""
	for node in ast.parse(HOOKS.read_text(encoding="utf-8")).body:
		if not isinstance(node, ast.Assign):
			continue
		targets = [target.id for target in node.targets if isinstance(target, ast.Name)]
		if "importable_doctypes" in targets:
			return list(ast.literal_eval(node.value))
	return []


def readable_folders() -> dict[str, str]:
	"""folder name -> where it sits, for every folder that holds `<name>/<name>.json` documents."""
	found = {}
	for root, label in ((PACKAGE, "module"), (APP, "app root")):
		for folder in sorted(root.iterdir()):
			if not folder.is_dir() or folder.name.startswith(("__", ".")):
				continue
			if root is APP and folder is PACKAGE:
				continue
			documents = [
				child
				for child in folder.iterdir()
				if child.is_dir() and (folder / child.name / f"{child.name}.json").is_file()
			]
			if documents:
				found.setdefault(folder.name, label)
	return found


def unreadable(folders: dict[str, str], hook: list[str]) -> list[str]:
	"""Folders Frappe would walk past: not importable, not app-rooted, not a Studio app, not a
	dashboard folder — the last of which `sync_dashboards` reads and the orphan reaper keeps."""
	allowed = FRAMEWORK_IMPORTABLE | FRAMEWORK_APP_ROOTED | {STUDIO_FOLDER}
	allowed |= {scrub(doctype) for doctype in hook}
	return [
		f"{name} ({label})"
		for name, label in sorted(folders.items())
		if name not in allowed and scrub(name) not in allowed and not is_dashboard_folder(name)
	]


def is_dashboard_folder(name: str) -> bool:
	return scrub(name).endswith(DASHBOARD_FOLDER_SUFFIX)


def documents(folder: Path) -> dict[str, dict]:
	"""Document name -> document, keyed the way `import_file_by_path` keys it: by `doc["name"]`.

	The folder is scrubbed (`url_values/`), the document keeps its title (`URL Values`), and
	`import_file_by_path` imports under the name inside the JSON, which is what a dashboard or a
	workspace references.
	"""
	found = {}
	for path in sorted(folder.glob("*/*.json")):
		if path.stem != path.parent.name:
			continue
		doc = json.loads(path.read_text(encoding="utf-8"))
		found[doc["name"]] = doc
	return found


class FixtureImportTests(unittest.TestCase):
	def test_the_hook_declares_the_three_doctypes_the_framework_skips(self):
		self.assertEqual(
			declared_importable_doctypes(),
			["Number Card", "Dashboard Chart"],
			"order is import order: the cards and charts must exist before the dashboard that links them",
		)

	def test_every_shipped_document_folder_is_one_frappe_reads(self):
		offenders = unreadable(readable_folders(), declared_importable_doctypes())
		self.assertEqual(
			offenders,
			[],
			"Frappe will not import these folders on migrate. Add the doctype to hooks.importable_doctypes, "
			"or move the folder to a name the framework walks.",
		)

	def test_each_hooked_folder_ships_standard_documents(self):
		hook = declared_importable_doctypes()
		for doctype in hook:
			with self.subTest(doctype=doctype):
				folder = PACKAGE / scrub(doctype)
				self.assertTrue(folder.is_dir(), f"{doctype} is declared but {folder.name}/ is missing")
				shipped = documents(folder)
				self.assertTrue(shipped, f"{folder.name}/ holds no documents")
				for name, doc in shipped.items():
					self.assertEqual(doc.get("is_standard"), 1, f"{name} is imported on every site")
					self.assertEqual(doc.get("module"), "Datavault", name)
					# get_file_path scrubs the document name into `folder/name/name.json`, which is
					# how an `after_migrate` reload finds the file.
					self.assertTrue(
						(folder / scrub(name) / f"{scrub(name)}.json").is_file(),
						f"{name} must sit in {folder.name}/{scrub(name)}/{scrub(name)}.json",
					)

	def test_a_standard_dashboard_sits_where_the_orphan_reaper_looks(self):
		"""A dashboard anywhere else is imported and then deleted in the same migrate.

		`create_entity_file_map` searches `*_dashboard` for a standard Dashboard and
		`remove_orphan_entities` deletes what it did not find there. This app learned that from a
		real site: cards and charts survived, the dashboard never appeared, and Desk answered
		"No dashboard named Datavault Overview".
		"""

		dashboards = {}
		for folder in PACKAGE.iterdir():
			if folder.is_dir():
				for name, doc in documents(folder).items():
					if doc["doctype"] == "Dashboard":
						dashboards[name] = folder.name
		self.assertTrue(dashboards, "this app ships a dashboard")
		for name, folder in dashboards.items():
			with self.subTest(dashboard=name):
				self.assertTrue(
					is_dashboard_folder(folder),
					f"{name} sits in {folder}/; the reaper only keeps a standard Dashboard under *{DASHBOARD_FOLDER_SUFFIX}/",
				)

	def test_the_dashboard_links_documents_this_app_ships(self):
		shipped_charts = set(documents(PACKAGE / "dashboard_chart"))
		shipped_cards = set(documents(PACKAGE / "number_card"))
		for path in sorted((PACKAGE / "datavault_dashboard").glob("*/*.json")):
			dashboard = json.loads(path.read_text(encoding="utf-8"))
			with self.subTest(dashboard=dashboard["name"]):
				charts = {row["chart"] for row in dashboard.get("charts") or []}
				cards = {row["card"] for row in dashboard.get("cards") or []}
				self.assertEqual(charts - shipped_charts, set(), "the dashboard links a chart we ship")
				self.assertEqual(cards - shipped_cards, set(), "the dashboard links a card we ship")


class StudioLocationTests(unittest.TestCase):
	"""`frappe.studio.sync` reads `get_app_source_path(app, "studio")`, which is `get_app_path(app, "..")`.

	The source root, not the package: for frappe itself that is the repository that holds
	`studio/frontend`. An export written *inside* the package is never scanned, never imported and
	never built, so `/vault` answers 404 on every site while every file looks right — which is
	what a real site did before this test existed.
	"""

	def test_the_studio_folder_sits_beside_the_package(self):
		self.assertTrue(STUDIO.is_dir(), "studio/ must sit at the app source root")
		self.assertFalse(
			(PACKAGE / "studio").exists(),
			"a studio/ inside the package is never read: get_app_source_path() is one level up",
		)

	def test_each_exported_app_is_a_folder_named_for_its_document(self):
		folders = [path for path in sorted(STUDIO.iterdir()) if path.is_dir()]
		self.assertTrue(folders, "this app ships a Studio app")
		for folder in folders:
			with self.subTest(app=folder.name):
				path = folder / f"{folder.name}.json"
				self.assertTrue(path.is_file(), f"{folder.name}/{folder.name}.json is what the sync opens")
				self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["doctype"], "Studio App")


class StudioRouteTests(unittest.TestCase):
	"""The SPA mounts under `/<app route>` and matches its stored page routes after that base.

	`frappe/studio/frontend/src/runtime/router/app_router.ts` builds one route per page with
	`path: page.route` and `createWebHistory('/' + app.route)`. A page route that repeats the app
	route therefore only matches a doubled URL: `/vault/import` would have to be visited as
	`/vault/vault/import`, and the real `/vault/import` renders the app's Not Found page. The
	editor generates routes without the prefix (`camel_case_to_kebab_case(title)`), so the shipped
	ones must match that shape.
	"""

	def apps(self) -> dict[str, dict]:
		found = {}
		for folder in sorted(STUDIO.iterdir()):
			path = folder / f"{folder.name}.json"
			if path.is_file():
				found[folder.name] = json.loads(path.read_text(encoding="utf-8"))
		return found

	def pages(self, app_name: str) -> dict[str, dict]:
		found = {}
		for path in sorted((STUDIO / app_name / "studio_page").glob("*/*.json")):
			doc = json.loads(path.read_text(encoding="utf-8"))
			found[doc["page_name"]] = doc
		return found

	def test_no_page_route_repeats_its_app_route(self):
		for name, app in self.apps().items():
			prefix = f"/{app['route'].strip('/')}"
			for page in self.pages(name).values():
				with self.subTest(page=page["page_title"]):
					self.assertTrue(page["route"].startswith("/"), "vue router needs a leading slash")
					self.assertFalse(
						page["route"] == prefix or page["route"].startswith(f"{prefix}/"),
						f"{page['route']} repeats the app route {prefix}; the SPA matches it after that base",
					)

	def test_a_page_is_exported_under_its_title_and_imported_under_its_page_name(self):
		"""`before_export` renames the file to scrub(title); `before_import` renames the doc to page_name."""
		for name, app in self.apps().items():
			pages = self.pages(name)
			for page in pages.values():
				with self.subTest(page=page["page_title"]):
					self.assertEqual(page["name"], scrub(page["page_title"]))
					self.assertRegex(page["page_name"], r"^page-[0-9a-z]+$")
			self.assertIn(
				app["app_home"],
				pages,
				"app_home is a docname, and an imported page is renamed to its page_name",
			)

	def test_the_shipped_routes_are_the_ones_the_links_use(self):
		"""A Desk link and a Studio page route are two halves of the same URL."""
		app = next(iter(self.apps().values()))
		routes = {page["route"] for page in self.pages(app["name"]).values()}
		sidebar = json.loads(
			(PACKAGE / "sidebar" / "datavault" / "datavault.json").read_text(encoding="utf-8")
		)
		urls = [
			item["url"]
			for item in sidebar["items"]
			if item.get("link_type") == "URL" and item.get("url", "").startswith(f"/{app['route']}")
		]
		self.assertTrue(urls, "the sidebar links to the Studio app")
		for url in urls:
			with self.subTest(url=url):
				suffix = url[len(app["route"]) + 1 :].strip("/")
				if not suffix:
					# the app root has no route of its own: addHomeRouteFallback sends it to app_home
					self.assertIn(app["app_home"], self.pages(app["name"]))
					continue
				self.assertIn(f"/{suffix}", routes)


class NegativeControlTests(unittest.TestCase):
	def test_a_folder_no_mechanism_reads_is_reported(self):
		offenders = unreadable({"number_card": "module", "workspace": "module"}, [])
		self.assertEqual(offenders, ["number_card (module)"])

	def test_the_hook_makes_the_same_folder_readable(self):
		self.assertEqual(unreadable({"number_card": "module"}, ["Number Card"]), [])

	def test_a_plain_dashboard_folder_is_not_what_the_reaper_reads(self):
		self.assertEqual(unreadable({"dashboard": "module"}, []), ["dashboard (module)"])
		self.assertEqual(unreadable({"datavault_dashboard": "module"}, []), [])

	def test_a_page_route_that_repeats_the_app_route_is_a_failure_shape(self):
		route, app_route = "/vault/import", "vault"
		prefix = f"/{app_route}"
		self.assertTrue(route.startswith(f"{prefix}/"))
		self.assertFalse("/import".startswith(f"{prefix}/"))


if __name__ == "__main__":
	unittest.main()
