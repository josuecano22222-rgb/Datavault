"""Ask an installed site whether Datavault arrived complete.

Two of this app's surfaces are created by `bench migrate` rather than by code: the standard
documents Desk reads (workspace, sidebar, dock, six number cards, four charts, the dashboard,
the print format) and the Studio app with its pages. Neither is visible from the app folder on
the site, so a site that was updated without a migrate looks installed and answers "No dashboard
named Datavault Overview" or 404 on `/vault`.

    bench --site <site> execute datavault.checks.verify_install

prints one line per surface and returns the same report as a dict, so a deploy script can fail
on it. The check only reads: it never creates a document or an index, and the index part is
`search.indexes.search_index_report`, which answers without issuing DDL.
"""

from __future__ import annotations

import json
from pathlib import Path

import frappe

from datavault import __version__

# Folders this app ships, and the DocType each holds. The module-rooted set is what
# `frappe.model.sync` walks (`IMPORTABLE_DOCTYPES` plus `hooks.importable_doctypes`); `dock` sits
# at the app root (`APP_ROOTED_DOCTYPES`); `studio` is imported by `frappe.studio.sync`.
MODULE_FOLDERS = {
	"workspace": "Workspace",
	"sidebar": "Sidebar",
	"page": "Page",
	"print_format": "Print Format",
	"number_card": "Number Card",
	"dashboard_chart": "Dashboard Chart",
	"datavault_dashboard": "Dashboard",
}
APP_FOLDERS = {"dock": "Dock"}


def package() -> Path:
	"""The app's Python package (`apps/datavault/datavault`)."""
	return Path(frappe.get_app_path("datavault"))


def source_root() -> Path:
	"""The app's repository root (`apps/datavault`), where `studio/` lives.

	`frappe.studio.sync` reads `get_app_source_path(app, "studio")`, and that helper is
	`get_app_path(app, "..")`: a Studio app belongs beside the package, not inside it.
	"""
	return package().parent


def shipped_documents() -> list[tuple[str, str]]:
	"""`(doctype, name)` for every standard document in this app's fixture tree."""

	expected = []
	roots = ((package() / "datavault", MODULE_FOLDERS), (package(), APP_FOLDERS))
	for root, folders in roots:
		for folder, doctype in folders.items():
			for path in sorted((root / folder).glob("*/*.json")):
				if path.stem != path.parent.name:
					continue
				document = json.loads(path.read_text(encoding="utf-8"))
				expected.append((document.get("doctype", doctype), document["name"]))
	return expected


def _exists(doctype: str, name: str | dict) -> bool:
	"""True when the document is there; a DocType this framework does not ship counts as absent."""

	try:
		return bool(frappe.db.exists(doctype, name))
	except Exception:
		return False


def _value(doctype: str, name: str, fieldname: str):
	try:
		return frappe.db.get_value(doctype, name, fieldname)
	except Exception:
		return None


def missing_documents(expected: list[tuple[str, str]] | None = None) -> list[dict]:
	"""Standard documents this app ships that the site does not have."""

	return [
		{"doctype": doctype, "name": name}
		for doctype, name in (expected if expected is not None else shipped_documents())
		if not _exists(doctype, name)
	]


def shipped_studio_apps() -> dict[str, dict]:
	"""`{app name: app document}` for every exported Studio app in this app."""

	found = {}
	for folder in sorted((source_root() / "studio").iterdir()):
		path = folder / f"{folder.name}.json"
		if path.is_file():
			found[folder.name] = json.loads(path.read_text(encoding="utf-8"))
	return found


def shipped_studio_pages(app_name: str) -> list[dict]:
	pages = []
	for path in sorted((source_root() / "studio" / app_name / "studio_page").glob("*/*.json")):
		pages.append(json.loads(path.read_text(encoding="utf-8")))
	return pages


def studio_bundle(app_name: str) -> dict:
	"""Whether `bench build` produced the bundle a standard Studio app is served from.

	`bench build --app <app>` runs `after_app_build`, which builds every standard Studio app of
	that app into `public/app_builds/<name>/`. Without it the renderer falls back to the editor's
	own bundle, so a site that migrated but never built serves the app differently — worth saying
	out loud rather than debugging from a blank page.
	"""

	for path in _bundle_paths(app_name):
		if path.is_file():
			return {"built": True, "manifest": str(path)}
	return {"built": False, "manifest": str(_bundle_paths(app_name)[0])}


def _bundle_paths(app_name: str) -> list[Path]:
	"""Where a standard Studio app's bundle can be: the app's public folder, or the bench assets.

	`bench build` writes into the app's `public/app_builds/`, and afterwards syncs that folder into
	`sites/assets/<app>/`, so which of the two exists depends on how far the build got. Asking only
	one of them told operators a working site was "not built".
	"""

	paths = [package() / "public" / "app_builds" / app_name / ".vite" / "manifest.json"]
	try:
		bench = Path(frappe.utils.get_bench_path())
	except Exception:
		return paths
	paths.append(
		bench / "sites" / "assets" / "datavault" / "app_builds" / app_name / ".vite" / "manifest.json"
	)
	return paths


def studio_report() -> dict:
	"""Whether the Standard Studio app and its pages exist on this site, and their routes."""

	apps = shipped_studio_apps()
	report = {"apps": {}, "ok": True}
	for name, shipped in apps.items():
		# `before_import` renames a page document to its `page_name`, so that is its docname here.
		pages = shipped_studio_pages(name)
		home = shipped.get("app_home")
		app = {
			"route": shipped.get("route"),
			"installed": _exists("Studio App", {"route": shipped.get("route")}),
			"pages": {},
			"home": home,
			"home_names_a_page": any(page.get("page_name") == home for page in pages),
			**studio_bundle(name),
		}
		for page in pages:
			docname = page.get("page_name")
			app["pages"][docname] = {
				"title": page.get("page_title"),
				"route": page.get("route"),
				"installed": _exists("Studio Page", docname),
				"published": bool(_value("Studio Page", docname, "published")),
			}
		# `addHomeRouteFallback` sends the app root to this page, so a missing home page is an
		# app whose `/vault` renders Not Found even though the app itself is installed.
		app["home_installed"] = bool(app["home_names_a_page"] and app["pages"].get(home, {}).get("installed"))
		app["ok"] = bool(
			app["installed"]
			and app["home_installed"]
			and all(page["installed"] and page["published"] for page in app["pages"].values())
		)
		report["apps"][name] = app
		report["ok"] = report["ok"] and app["ok"]
	return report


def translation_report() -> dict:
	"""The runtime translation catalogue, which Desk loads instead of the compiled `.mo`."""

	path = package() / "translations" / "ar.csv"
	return {"catalogue": path.name, "present": path.is_file()}


def index_report() -> dict:
	from datavault.search.indexes import search_index_report

	try:
		return search_index_report()
	except Exception as error:  # a DocType that was never migrated has no table to inspect
		return {"error": f"{type(error).__name__}: {error}", "missing": [], "total": 0}


def verify_install(expected: list[tuple[str, str]] | None = None) -> dict:
	"""Report what is missing and print it. Never raises for a missing surface."""

	documents = shipped_documents() if expected is None else expected
	missing = missing_documents(documents)
	studio = studio_report()
	indexes = index_report()
	translations = translation_report()
	report = {
		"app": "datavault",
		"version": __version__,
		"site": getattr(getattr(frappe, "local", None), "site", None),
		"documents": {"expected": len(documents), "missing": missing},
		"studio": studio,
		"indexes": indexes,
		"translations": translations,
	}
	report["ok"] = bool(not missing and studio["ok"] and translations["present"] and not indexes.get("error"))

	print(f"Datavault {report['version']} on {report['site'] or 'this site'}:")
	print(f"  standard documents: {len(documents) - len(missing)}/{len(documents)} present")
	for document in missing:
		print(f"    missing: {document['doctype']} {document['name']}")
	for name, app in studio["apps"].items():
		state = "installed" if app["installed"] else "missing"
		print(f"  Studio app {name} (/{app['route']}): {state}")
		for page in app["pages"].values():
			page_state = (
				"published" if page["published"] else ("unpublished" if page["installed"] else "missing")
			)
			print(f"    page {page['title']} ({page['route']}): {page_state}")
		if app["installed"] and not app["built"]:
			print(f"    not built: run bench build --app datavault (expected {app['manifest']})")
		if not app["home_names_a_page"]:
			print(f"    app_home ({app['home']}) does not name one of its pages")
		elif not app["home_installed"]:
			print(f"    the home page {app['home']} is missing on this site")
	if indexes.get("error"):
		print(f"  search indexes: could not be inspected ({indexes['error']})")
	else:
		print(f"  search indexes: {indexes['total'] - len(indexes['missing'])}/{indexes['total']} present")
		for name in indexes["missing"]:
			print(f"    missing: {name}")
		if not indexes["partial_search_indexed"] and indexes["postgres"]:
			print("    pg_trgm is not enabled, so partial searches stay slow")
	print(f"  Arabic catalogue: {'present' if translations['present'] else 'missing'}")
	if not report["ok"]:
		print("Datavault is incomplete on this site. Run bench migrate, then check again.")
	return report


def report_after_migrate() -> None:
	"""Say something only when the migrate left this site incomplete.

	`frappe.migrate` runs `sync_all` before the `after_migrate` hooks and each app's hooks after
	the framework's, so by the time this runs the standard documents and the Studio app are either
	imported or not. Silence on a healthy site keeps `bench migrate` output unchanged.
	"""

	if not verify_install()["ok"]:
		print(
			"Datavault: this site is missing part of the app; run the check again after fixing the lines above."
		)
