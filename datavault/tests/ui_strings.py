"""Which strings this app's interfaces show, and how the Arabic catalog is read.

`bench generate-pot-file` is still the authority on what Babel extracts; this module mirrors the
rules for the surfaces this app ships, so a bench-free test can keep `locale/ar.po` honest between
bench runs. The rules:

- Python: `_("…")` and `frappe._("…")`, including literals concatenated across lines
- JavaScript and Vue: `__("…")` / `__('…')`
- Jinja and print formats: `_("…")` inside `{{ }}`
- DocType JSON: field labels and descriptions
- Workspace JSON: shortcut, link, card, chart, and quick-list labels, link descriptions, and the
  HTML of text blocks
- Number Card, Dashboard Chart, Dashboard, and Sidebar JSON: the labels those surfaces render
- Studio page JSON: page and tab titles, and every `t("…")` inside a block binding

Deliberately not extracted, because they are identifiers rather than prose: Select option codes
and naming-series patterns, built `*.bundle.js` files, and the tests themselves.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

APP = Path(__file__).resolve().parents[1]

# `frappe._(…)` and `window.__(…)` are the same translators as a bare `_`/`__`, so the lookbehind
# only refuses word characters. The literals are captured without insisting on the closing
# parenthesis: `__("{0} rows", [count])` passes arguments and is still one message.
PY_CALL = re.compile(r'(?<![\w])_\(\s*((?:"(?:[^"\\]|\\.)*"\s*)+)')
PY_CALL_SINGLE = re.compile(r"(?<![\w])_\(\s*((?:'(?:[^'\\]|\\.)*'\s*)+)")
JS_CALL = re.compile(r'(?<![\w])__\(\s*((?:"(?:[^"\\]|\\.)*"\s*)+)')
JS_CALL_SINGLE = re.compile(r"(?<![\w])__\(\s*((?:'(?:[^'\\]|\\.)*'\s*)+)")
JINJA_CALL = re.compile(r'\{\{-?\s*(?:_|__)\(\s*"((?:[^"\\]|\\.)*)"')
T_CALL = re.compile(r'(?<![\w$.])t\(\s*"([^"]+)"')
T_CALL_SINGLE = re.compile(r"(?<![\w$.])t\(\s*'([^']+)'")
LITERAL = re.compile(r'"((?:[^"\\]|\\.)*)"|\'((?:[^\'\\]|\\.)*)\'')


def unescape(value: str) -> str:
	return (
		value.replace('\\"', '"')
		.replace("\\'", "'")
		.replace("\\\\", "\\")
		.replace("\\n", "\n")
		.replace("\\t", "\t")
	)


def _join(body: str) -> str:
	"""Concatenated literals are one message: `"A {0} that " "differs"` reads as one string."""
	parts = [
		match.group(1) if match.group(1) is not None else match.group(2) for match in LITERAL.finditer(body)
	]
	if not parts:
		# Patterns that already capture the message itself (Jinja, `t("…")`) need no joining.
		return unescape(body)
	return unescape("".join(parts))


def call_strings(text: str, *patterns) -> list[str]:
	found = []
	for pattern in patterns:
		found.extend(_join(match.group(1)) for match in pattern.finditer(text))
	return found


def python_strings(path: Path) -> list[str]:
	return call_strings(path.read_text(encoding="utf-8"), PY_CALL, PY_CALL_SINGLE)


def script_strings(path: Path) -> list[str]:
	return call_strings(path.read_text(encoding="utf-8"), JS_CALL, JS_CALL_SINGLE)


def jinja_strings(path: Path) -> list[str]:
	return call_strings(path.read_text(encoding="utf-8"), JINJA_CALL)


def print_format_strings(path: Path) -> list[str]:
	"""A print format keeps its template in JSON, escaped once more inside the field."""
	doc = json.loads(path.read_text(encoding="utf-8"))
	html = (doc.get("html") or "").replace('\\"', '"')
	return call_strings(html, JINJA_CALL)


# Frappe extracts a Select field's options as translatable text except for these fieldnames,
# whose options are formats or identifiers rather than prose.
EXCLUDE_SELECT_OPTIONS = {
	"naming_series",
	"number_format",
	"float_precision",
	"currency_precision",
	"minimum_password_score",
	"icon",
}


def doctype_strings(path: Path) -> list[str]:
	"""A DocType's name, its field labels and descriptions, its Select options, and its roles.

	The name and the role names are extracted too: both are shown in the Desk, and `_()` around a
	role name is how Frappe translates one.
	"""
	doc = json.loads(path.read_text(encoding="utf-8"))
	found = [doc["name"]] if doc.get("name") else []
	if doc.get("description"):
		found.append(doc["description"])
	for field in doc.get("fields", []):
		for key in ("label", "description"):
			if field.get(key):
				found.append(field[key])
		if field.get("fieldtype") == "Select" and field.get("options"):
			if field.get("fieldname") not in EXCLUDE_SELECT_OPTIONS:
				found.extend(
					option for option in str(field["options"]).split("\n") if option and not option.isdigit()
				)
	for permission in doc.get("permissions", []):
		if permission.get("role"):
			found.append(permission["role"])
	for link in doc.get("links", []):
		if link.get("group"):
			found.append(link["group"])
	return found


def workspace_strings(path: Path) -> list[str]:
	doc = json.loads(path.read_text(encoding="utf-8"))
	found = []
	found.append(doc["label"])
	for row in doc.get("shortcuts", []):
		found.append(row["label"])
		if row.get("format"):
			found.append(row["format"])
	for row in doc.get("links", []):
		found.append(row["label"])
		if row.get("description"):
			found.append(row["description"])
	for key in ("number_cards", "charts", "quick_lists"):
		for row in doc.get(key, []):
			found.append(row["label"])
	for block in json.loads(doc.get("content") or "[]"):
		# `paragraph` is the block type the Desk renders (and extracts) for workspace text.
		if block["type"] in {"paragraph", "header"}:
			found.append(block["data"]["text"])
	return found


def desk_json_strings(path: Path) -> list[str]:
	doc = json.loads(path.read_text(encoding="utf-8"))
	found = []
	for key in ("label", "chart_name", "dashboard_name", "empty_state_message", "report_name", "title"):
		if isinstance(doc.get(key), str):
			found.append(doc[key])
	for row in doc.get("items") or []:
		if row.get("label"):
			found.append(row["label"])
	return found


READERS = (
	("**/*.py", python_strings),
	("**/*.js", script_strings),
	("**/*.vue", script_strings),
	("**/*.html", jinja_strings),
	("**/print_format/*/*.json", print_format_strings),
	("**/doctype/*/*.json", doctype_strings),
	("**/workspace/*/*.json", workspace_strings),
	("**/number_card/*/*.json", desk_json_strings),
	("**/dashboard_chart/*/*.json", desk_json_strings),
	("**/*_dashboard/*/*.json", desk_json_strings),
	("**/sidebar/*/*.json", desk_json_strings),
)


def _skip(path: Path) -> bool:
	parts = path.relative_to(APP).parts
	if "__pycache__" in parts or "dist" in parts:
		return True
	if parts[0] == "tests":
		return True
	# `*.bundle.js` here is hand-written app source that mounts the Vue pages, not build output.
	return False


def ui_strings() -> dict[str, set[str]]:
	"""Every UI string the app ships, mapped to the files that carry it."""
	found: dict[str, set[str]] = {}
	seen: set[Path] = set()
	for pattern, reader in READERS:
		for path in sorted(APP.glob(pattern)):
			if path in seen or _skip(path):
				continue
			seen.add(path)
			for value in reader(path):
				if value.strip():
					found.setdefault(value, set()).add(path.relative_to(APP.parent).as_posix())
	return found


def po_entries(text: str) -> list[dict[str, str]]:
	"""Parse a PO file strictly enough to catch what a compiler would reject."""
	entries = []
	current: dict[str, str] = {}
	field = None
	for number, line in enumerate(text.splitlines(), 1):
		if line.startswith("#"):
			continue
		if not line.strip():
			if current.get("msgid"):
				entries.append(current)
			current, field = {}, None
			continue
		for keyword in ("msgid", "msgstr"):
			if line.startswith(f"{keyword} "):
				value = line[len(keyword) + 1 :]
				if not (value.startswith('"') and value.endswith('"')):
					raise ValueError(f"line {number}: {keyword} is not one quoted string: {line!r}")
				current[keyword] = unescape(value[1:-1])
				field = keyword
				break
		else:
			if line.startswith('"') and line.endswith('"') and field:
				current[field] = current.get(field, "") + unescape(line[1:-1])
			else:
				raise ValueError(f"line {number}: unexpected line in a PO file: {line!r}")
	if current.get("msgid"):
		entries.append(current)
	return entries
