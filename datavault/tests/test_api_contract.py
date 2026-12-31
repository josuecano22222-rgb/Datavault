"""Tests that the pages and the server agree on the methods they call.

No Frappe and no bench. The failure this guards against was seen on a live site:

    Failed to get method for command datavault.db_import.get_database_import_capacity
    with module 'datavault.db_import' has no attribute 'get_database_import_capacity'

A method name the server does not expose is a 417 the page can only show as an error, so every
name a page calls is checked against the module's own source, Frappe's `@frappe.whitelist()`
requirement included. Importing the modules would need Frappe, so they are read with `ast`.

Only call sites count: a `datavault.search.preferences` string in `localStorage` is a key, not a
method, which is why the extractor looks at `call(...)` and `method: ...` rather than at every
dotted string in the file.
"""

from __future__ import annotations

import ast
import json
import re
import unittest
from pathlib import Path

# The app package: the modules live here, and so do `public/` and `studio/`.
APP = Path(__file__).resolve().parent.parent

# `call("datavault.x.y", …)` is the Vue pages' wrapper around `frappe.call`.
CALL = re.compile(r"""\bcall\(\s*["'](datavault(?:\.[a-z_][a-z0-9_]*)+)["']""")
# `method: "datavault.x.y"` and `method = "datavault.x.y"` cover Desk JS and anything not on the wrapper.
METHOD = re.compile(r"""\bmethod["']?\s*[:=]\s*["'](datavault(?:\.[a-z_][a-z0-9_]*)+)["']""")
# A method name also travels as a bare argument: `jobAction("pause", "datavault.db_import.pause_…")`.
LITERAL = re.compile(r"""["'](datavault(?:\.[a-z_][a-z0-9_]*){2,})["']""")
# …which a browser storage key looks like too, so those lines are read for calls only.
STORAGE = re.compile(r"localStorage|sessionStorage")

SCRIPTS = ("public/js/**/*.js", "public/js/**/*.vue", "datavault/page/**/*.js")
STUDIO_PAGES = "studio/*/studio_page/*/*.json"


def script_call_sites() -> list[Path]:
	found: list[Path] = []
	for pattern in SCRIPTS:
		found.extend(path for path in APP.glob(pattern) if "dist" not in path.parts)
	return sorted(set(found))


def studio_call_sites() -> list[Path]:
	# `studio/` sits at the app source root, beside the package: get_app_source_path(app, "studio")
	return sorted(APP.parent.glob(STUDIO_PAGES))


def referenced_methods() -> dict[str, set[str]]:
	"""Every method a page calls, with the files calling it."""

	referenced: dict[str, set[str]] = {}

	def record(name: str, path: Path) -> None:
		referenced.setdefault(name, set()).add(path.relative_to(APP).as_posix())

	for path in script_call_sites():
		text = path.read_bytes().decode("utf-8", errors="ignore")
		for pattern in (CALL, METHOD):
			for match in pattern.finditer(text):
				record(match.group(1), path)
		lines = text.splitlines()
		for index, line in enumerate(lines):
			# A storage call often puts its key on the next line, so the window matters.
			window = lines[max(index - 3, 0) : index + 4]
			if any(STORAGE.search(near) for near in window):
				continue
			for match in LITERAL.finditer(line):
				record(match.group(1), path)

	for path in studio_call_sites():
		doc = json.loads(path.read_text(encoding="utf-8"))
		resources = doc.get("page_resources")
		if isinstance(resources, str):
			resources = json.loads(resources or "[]")
		for resource in resources or []:
			url = str(resource.get("url") or "")
			# Only an API Resource names a server method; a DocType resource names a DocType.
			if resource.get("resource_type") == "API Resource" and url.startswith("datavault."):
				record(url, path)
	return referenced


def module_source(module: str) -> Path | None:
	"""`datavault.db_import` → `db_import.py`; `datavault.api.search` → `api/search.py`."""

	parts = module.split(".")[1:]
	for depth in range(len(parts), 0, -1):
		candidate = APP.joinpath(*parts[:depth]).with_suffix(".py")
		if candidate.is_file():
			return candidate
		candidate = APP.joinpath(*parts[:depth], "__init__.py")
		if candidate.is_file():
			return candidate
	return None


def whitelisted_functions(path: Path) -> set[str]:
	"""The functions in this file that Frappe may call over HTTP."""

	whitelisted: set[str] = set()
	for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
		if not isinstance(node, ast.FunctionDef):
			continue
		for decorator in node.decorator_list:
			target = decorator.func if isinstance(decorator, ast.Call) else decorator
			name = getattr(target, "attr", getattr(target, "id", ""))
			if name in {"whitelist", "whitelist_with_mcp"}:
				whitelisted.add(node.name)
	return whitelisted


class ApiContractTests(unittest.TestCase):
	def test_every_called_method_exists_and_is_whitelisted(self):
		referenced = referenced_methods()
		self.assertTrue(referenced, "no call sites found; the patterns are wrong")
		offenders = []
		for name, files in sorted(referenced.items()):
			module, _, function = name.rpartition(".")
			source = module_source(module)
			if source is None:
				offenders.append(f"{name}: no module file for {module} ({', '.join(sorted(files))})")
			elif function not in whitelisted_functions(source):
				offenders.append(
					f"{name}: {source.relative_to(APP).as_posix()} does not expose a whitelisted "
					f"{function}() ({', '.join(sorted(files))})"
				)
		self.assertEqual(offenders, [], "\n".join(offenders))

	def test_the_import_page_methods_are_all_covered(self):
		"""The importer is the page people keep open, so its calls are listed rather than sampled."""

		names = {name for name in referenced_methods() if name.startswith("datavault.db_import.")}
		self.assertEqual(
			names,
			{
				"datavault.db_import.cancel_database_import",
				"datavault.db_import.get_database_import_capacity",
				"datavault.db_import.get_database_import_status",
				"datavault.db_import.import_database_api",
				"datavault.db_import.inspect_database_api",
				"datavault.db_import.list_database_import_jobs",
				"datavault.db_import.pause_database_import",
				"datavault.db_import.resume_database_import",
				"datavault.db_import.retry_failed_database_import",
				"datavault.db_import.set_database_import_lanes",
				"datavault.db_import.set_database_import_pacing",
			},
		)

	def test_a_method_that_lost_its_decorator_is_reported(self):
		"""The guard above is worth having only if a missing `@frappe.whitelist()` fails it."""

		source = APP / "db_import.py"
		whitelisted = whitelisted_functions(source)
		for name in ("inspect_database_api", "get_database_import_capacity"):
			with self.subTest(method=name):
				self.assertIn(name, whitelisted)

	def test_a_local_storage_key_is_not_mistaken_for_a_method(self):
		keys = {name for name in referenced_methods() if name == "datavault.search.preferences"}
		self.assertEqual(keys, set())

	def test_the_studio_api_resources_are_real_methods(self):
		"""A Studio resource pointing at a missing method renders an empty block, silently."""

		studio = {name for name in referenced_methods() if name.startswith("datavault.")}
		self.assertTrue(studio, "the Studio pages named no datavault method; the extractor is wrong")
		offenders = []
		for path in studio_call_sites():
			doc = json.loads(path.read_text(encoding="utf-8"))
			resources = doc.get("page_resources")
			if isinstance(resources, str):
				resources = json.loads(resources or "[]")
			for resource in resources or []:
				url = str(resource.get("url") or "")
				if resource.get("resource_type") != "API Resource" or not url.startswith("datavault."):
					continue
				module, _, function = url.rpartition(".")
				source = module_source(module)
				if source is None or function not in whitelisted_functions(source):
					offenders.append(f"{path.relative_to(APP).as_posix()}: {url}")
		self.assertEqual(offenders, [], "\n".join(offenders))


if __name__ == "__main__":
	unittest.main()
