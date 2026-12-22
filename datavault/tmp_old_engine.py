"""Permission-aware, paginated Datavault search with plaintext values.

The engine builds SQL only from whitelisted DocType/field metadata. Values are
always bound parameters. Passwords are treated as plain text for now.
"""

from __future__ import annotations

import json
from contextlib import nullcontext
from datetime import datetime, timedelta
from functools import partial
from typing import Any
from zoneinfo import ZoneInfo

import frappe

from datavault.api.security import (
	column_name,
	permission_query_conditions,
	qualified_column,
	require_permission,
	table_name,
	validate_pagination,
	validate_sort,
)
from datavault.datavault_config import (
	FIELD_ALIASES,
	PRIMARY_DOCTYPE,
	SEARCH_MODES,
	TYPE_FIELDS,
	VALUE_FIELDS,
	DatavaultValidationError,
)
from datavault.native_values import permitted_fields, readable_entry_value_fields
from datavault.search.filters import (
	DATE_FIELDS,
	PRIMARY_FIELDS,
	FilterCondition,
	FilterGroup,
	parse_filter_groups,
)
from datavault.search_query import SearchNode, parse_query
from datavault.translation import _

# Passwords differ by case. For the other fields PostgreSQL has to be told to ignore
# case; MariaDB's collation already does, for every field.
_CASE_INSENSITIVE_FIELDS = frozenset(VALUE_FIELDS) - {"password"}


class _Params:
	"""Named bind parameters, including Frappe's conventional user parameter."""

	def __init__(self):
		self.values: dict[str, Any] = {"user": frappe.session.user}
		self.counter = 0

	def add(self, value: Any) -> str:
		key = f"datavault_p{self.counter}"
		self.counter += 1
		self.values[key] = value
		return f"%({key})s"


def _list_value(value: Any) -> list:
	if value is None or value == "":
		return []
	if isinstance(value, str):
		text = value.strip()
		if text.startswith("["):
			try:
				value = json.loads(text)
			except (TypeError, ValueError):
				frappe.throw(_("Invalid list parameter"), frappe.ValidationError)
		else:
			value = [part.strip() for part in text.split(",") if part.strip()]
	if not isinstance(value, (list, tuple, set)):
		value = [value]
	return list(value)


def naming_series_options() -> list[str]:
	"""Return the installed naming series, with static options as a safe fallback."""

	try:
		field = frappe.get_meta(PRIMARY_DOCTYPE).get_field("naming_series")
		options = [option.strip() for option in (field.options or "").splitlines() if option.strip()]
	except Exception:
		# Metadata may not be ready during installation.
		options = []
	return options or ["DER-.####", "DER-.YY.-.####"]


def _fold_case(expression: str, *, ascii_only: bool = False) -> str:
	"""Make a comparison operand case-insensitive without defeating indexes.

	Frappe creates MariaDB tables with a case-insensitive collation, so wrapping the
	column in LOWER() changes nothing except preventing use of its index.

	PostgreSQL's LOWER() follows the database locale, which is many times slower than
	folding A to Z. ``ascii_only`` says the search text needs nothing more than that.
	"""

	db_type = getattr(frappe.db, "db_type", None) or getattr(frappe.conf, "db_type", None) or "mariadb"
	if db_type == "mariadb":
		return expression
	return f'LOWER({expression} COLLATE "C")' if ascii_only else f"LOWER({expression})"


def _matching_types(term: str, mode: str) -> list[str]:
	"""Return the combination types a search term matches.

	There are only a few, all known here, so no Entry has to be read to compare them.
	"""

	term = term.lower()
	test = {
		"exact": lambda name: name == term,
		"prefix": lambda name: name.startswith(term),
		"suffix": lambda name: name.endswith(term),
	}.get(mode, lambda name: term in name)
	return [name for name in TYPE_FIELDS if test(name.lower())]


def _escape_like(value: str) -> str:
	return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _date_value(value: Any, *, end: bool = False) -> str:
	if value in (None, ""):
		return ""
	text = str(value).strip()
	try:
		if len(text) == 10:
			parsed = datetime.strptime(text, "%Y-%m-%d")
			if end:
				parsed += timedelta(days=1)
			return parsed.strftime("%Y-%m-%d %H:%M:%S")
		parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
	except ValueError:
		frappe.throw(_("Invalid date filter"), frappe.ValidationError)
	if parsed.tzinfo is not None:
		# Frappe stores naive timestamps in the site's time zone.
		from frappe.utils import get_system_timezone

		parsed = parsed.astimezone(ZoneInfo(get_system_timezone())).replace(tzinfo=None)
	if end:
		# Callers compare with "<", but an exact end time is itself included.
		parsed += timedelta(microseconds=1)
	return parsed.isoformat(sep=" ")


def _flatten_plan(node: dict, depth: int = 0) -> list[dict]:
	row = {key: value for key, value in node.items() if not isinstance(value, (list, dict))}
	rows = [{"depth": depth, **row}]
	for child in node.get("Plans", ()):
		rows.extend(_flatten_plan(child, depth + 1))
	return rows


class SearchEngine:
	def __init__(
		self,
		root: SearchNode | None = None,
		*,
		mode: str = "partial",
		scopes: Any = None,
		types: Any = None,
		filters: dict | None = None,
		include_password: bool = True,
		sort: list[dict[str, str]] | None = None,
		filter_groups: Any = None,
	):
		require_permission(PRIMARY_DOCTYPE, "read")
		# Raw SQL must apply the same field-level read boundary as Frappe's
		# document/query loaders.  Compute this once per request/engine so a
		# large export does not repeatedly reload DocType metadata.
		self._readable_value_fields = frozenset(readable_entry_value_fields())
		self._permitted_primary_fields = permitted_fields(PRIMARY_DOCTYPE)
		if mode not in SEARCH_MODES:
			frappe.throw(_("Invalid search mode"), frappe.ValidationError)
		self.root = root
		self.mode = mode
		# Keep the old argument accepted by callers, but passwords are always
		# included now that they are intentionally stored and returned as text.
		self.include_password = True
		self.scopes = self._normalize_scopes(scopes)
		self.types = self._normalize_types(types)
		self.filters = filters or {}
		self._permission_conditions: dict[str, str] = {}
		if not isinstance(self.filters, dict):
			frappe.throw(_("Invalid advanced filters"), frappe.ValidationError)
		self.sort = validate_sort(sort)
		try:
			self.filter_root = parse_filter_groups(filter_groups)
		except DatavaultValidationError as exc:
			frappe.throw(str(exc), frappe.ValidationError)

	def _normalize_scopes(self, scopes: Any) -> set[str]:
		if scopes is None or scopes == "":
			return set(VALUE_FIELDS)
		values = _list_value(scopes)
		if "all" in values:
			return set(VALUE_FIELDS)
		if not values:
			return set()
		result: set[str] = set()
		for value in values:
			alias = str(value).strip().lower()
			if alias not in FIELD_ALIASES and alias not in VALUE_FIELDS:
				frappe.throw(_("Invalid search scope"), frappe.ValidationError)
			result.add(FIELD_ALIASES.get(alias, alias))
		return result

	def _normalize_types(self, types: Any) -> list[str]:
		values = _list_value(types)
		result = [str(value) for value in values]
		if any(value not in TYPE_FIELDS for value in result):
			frappe.throw(_("Invalid combination type filter"), frappe.ValidationError)
		return result

	def _permission(self, doctype: str) -> str:
		if doctype not in self._permission_conditions:
			self._permission_conditions[doctype] = permission_query_conditions(doctype)
		return self._permission_conditions[doctype]

	def _value_condition(
		self,
		column: str,
		value: str,
		params: _Params,
		*,
		case_insensitive: bool = False,
		mode: str | None = None,
	) -> str:
		fold = partial(_fold_case, ascii_only=value.isascii())
		selected_mode = mode or self.mode
		if selected_mode not in SEARCH_MODES:
			frappe.throw(_("Invalid search mode"), frappe.ValidationError)
		if selected_mode in {"multi", "boolean"}:
			selected_mode = "partial"
		if selected_mode == "exact":
			if case_insensitive:
				return f"{fold(column)} = {fold(params.add(value))}"
			return f"{column} = {params.add(value)}"
		escaped = _escape_like(value)
		if selected_mode == "prefix":
			pattern = f"{escaped}%"
		elif selected_mode == "suffix":
			pattern = f"%{escaped}"
		else:
			pattern = f"%{escaped}%"
		if case_insensitive:
			return f"{fold(column)} LIKE {fold(params.add(pattern))}"
		return f"{column} LIKE {params.add(pattern)}"

	@staticmethod
	def _primary_column(fieldname: str) -> str:
		return qualified_column(PRIMARY_DOCTYPE, fieldname)

	def _require_primary_read(self, fieldname: str) -> None:
		if fieldname not in self._permitted_primary_fields:
			frappe.throw(_("You do not have permission to filter this field"), frappe.PermissionError)

	def _term_condition(self, term: SearchNode, params: _Params) -> str:
		if term.field and term.field not in self.scopes:
			frappe.throw(_("The selected scope does not include this field"), frappe.ValidationError)
		if term.field and term.field not in self._readable_value_fields:
			frappe.throw(_("You do not have permission to search this field"), frappe.PermissionError)

		fields = (
			[term.field]
			if term.field
			else [
				field
				for field in VALUE_FIELDS
				if field in self.scopes and field in self._readable_value_fields
			]
		)
		conditions: list[str] = []
		# A global all-type search also covers the primary entry's own searchable
		# system fields. A field/scope-restricted search does not do so.
		if not term.field and len(self.scopes) == len(VALUE_FIELDS):
			if "type" in self._permitted_primary_fields:
				types = [params.add(name) for name in _matching_types(term.value, self.mode)]
				if types:
					conditions.append(f"{self._primary_column('type')} IN ({', '.join(types)})")
			for primary_field in ("name", "naming_series"):
				if primary_field in self._permitted_primary_fields:
					conditions.append(
						self._value_condition(
							self._primary_column(primary_field),
							term.value,
							params,
							case_insensitive=True,
						)
					)

		for fieldname in fields:
			doctype, value_field, _value_label, _entry_field = VALUE_FIELDS[fieldname]
			if fieldname not in self._readable_value_fields:
				continue
			special_table = table_name(doctype)
			value_column = qualified_column(doctype, value_field)
			value_condition = self._value_condition(
				value_column,
				term.value,
				params,
				case_insensitive=fieldname in _CASE_INSENSITIVE_FIELDS,
			)
			condition = (
				f"EXISTS (SELECT 1 FROM {special_table} "
				f"WHERE {qualified_column(doctype, 'name')} = {self._primary_column(fieldname)} "
				f"AND {value_condition}"
			)
			permission = self._permission(doctype)
			if permission:
				condition += f" AND ({permission})"
			condition += ")"
			conditions.append(condition)
		if not conditions:
			return "1=0"
		if len(conditions) == 1:
			return conditions[0]
		return "(" + " OR ".join(conditions) + ")"

	def _in_condition(
		self,
		column: str,
		values: tuple[Any, ...],
		params: _Params,
		*,
		case_insensitive: bool = False,
	) -> str:
		if not values:
			return "1=0"
		fold = partial(_fold_case, ascii_only=all(str(value).isascii() for value in values))
		placeholders = []
		for value in values:
			placeholder = params.add(value)
			placeholders.append(fold(placeholder) if case_insensitive else placeholder)
		if case_insensitive:
			return f"{fold(column)} IN ({', '.join(placeholders)})"
		return f"{column} IN ({', '.join(placeholders)})"

	def _structured_specialized_condition(self, condition: FilterCondition, params: _Params) -> str:
		fieldname = condition.field
		if fieldname not in self._readable_value_fields:
			frappe.throw(_("You do not have permission to filter this field"), frappe.PermissionError)
		doctype, value_field, _value_label, _entry_field = VALUE_FIELDS[fieldname]
		special_table = table_name(doctype)
		name_column = qualified_column(doctype, "name")
		value_column = qualified_column(doctype, value_field)
		link_column = self._primary_column(fieldname)
		exists = f"EXISTS (SELECT 1 FROM {special_table} WHERE {name_column} = {link_column}"
		permission = self._permission(doctype)
		if permission:
			exists += f" AND ({permission})"
		if condition.operator in {"is_empty", "is_not_empty"}:
			# Look at the Link itself: a value the user may not read is not empty.
			empty = f"({link_column} IS NULL OR {link_column} = '')"
			return empty if condition.operator == "is_empty" else f"NOT {empty}"

		case_insensitive = fieldname in _CASE_INSENSITIVE_FIELDS
		if condition.operator == "in":
			value_condition = self._in_condition(
				value_column, condition.value, params, case_insensitive=case_insensitive
			)
		else:
			mode = {
				"contains": "partial",
				"exact": "exact",
				"starts_with": "prefix",
				"ends_with": "suffix",
			}[condition.operator]
			value_condition = self._value_condition(
				value_column,
				condition.value,
				params,
				case_insensitive=case_insensitive,
				mode=mode,
			)
		return f"{exists} AND ({value_condition}))"

	def _structured_primary_condition(self, condition: FilterCondition, params: _Params) -> str:
		fieldname = condition.field
		self._require_primary_read(fieldname)
		column = self._primary_column(fieldname)
		operator = condition.operator
		if operator in {"is_empty", "is_not_empty"}:
			if fieldname in DATE_FIELDS or fieldname == "docstatus":
				condition_sql = f"{column} IS NULL" if operator == "is_empty" else f"{column} IS NOT NULL"
			else:
				condition_sql = (
					f"({column} IS NULL OR TRIM({column}) = '')"
					if operator == "is_empty"
					else f"({column} IS NOT NULL AND TRIM({column}) <> '')"
				)
			return condition_sql

		if fieldname in DATE_FIELDS:
			if operator == "between":
				start, end = condition.value
				return (
					f"({column} >= {params.add(_date_value(start))} "
					f"AND {column} < {params.add(_date_value(end, end=True))})"
				)
			if operator == "on_or_after":
				return f"{column} >= {params.add(_date_value(condition.value))}"
			if operator == "on_or_before":
				return f"{column} < {params.add(_date_value(condition.value, end=True))}"

		case_insensitive = fieldname in {"name", "type", "naming_series"}
		if operator == "in":
			values = condition.value
			if fieldname == "docstatus":
				values = tuple(int(value) for value in values)
			return self._in_condition(column, values, params, case_insensitive=case_insensitive)
		if fieldname == "docstatus":
			return f"{column} = {params.add(int(condition.value))}"
		mode = {
			"contains": "partial",
			"exact": "exact",
			"starts_with": "prefix",
			"ends_with": "suffix",
		}[operator]
		return self._value_condition(
			column,
			condition.value,
			params,
			case_insensitive=case_insensitive,
			mode=mode,
		)

	def _structured_condition(self, condition: FilterCondition, params: _Params) -> str:
		if condition.field in VALUE_FIELDS:
			return self._structured_specialized_condition(condition, params)
		if condition.field in PRIMARY_FIELDS:
			return self._structured_primary_condition(condition, params)
		frappe.throw(_("The filter contains an unsupported field"), frappe.ValidationError)

	def _structured_group_condition(self, group: FilterGroup, params: _Params) -> str | None:
		parts = [self._structured_condition(condition, params) for condition in group.conditions]
		parts.extend(
			condition
			for child in group.groups
			if (condition := self._structured_group_condition(child, params)) is not None
		)
		parts = [part for part in parts if part]
		if not parts:
			return None
		joiner = " AND " if group.match == "all" else " OR "
		condition_sql = f"({joiner.join(parts)})"
		return f"NOT {condition_sql}" if group.negate else condition_sql

	def _node_condition(self, node: SearchNode, params: _Params) -> str:
		if node.kind == "term":
			return self._term_condition(node, params)
		if node.kind == "not":
			return f"NOT ({self._node_condition(node.children[0], params)})"
		operator = " AND " if node.kind == "and" else " OR "
		return "(" + operator.join(self._node_condition(child, params) for child in node.children) + ")"

	def _advanced_conditions(self, where: list[str], params: _Params) -> None:
		primary = self._primary_column
		combination_type = self.filters.get("combination_type") or self.filters.get("type")
		if combination_type or self.types:
			self._require_primary_read("type")
		if combination_type:
			if combination_type not in TYPE_FIELDS:
				frappe.throw(_("Invalid combination type filter"), frappe.ValidationError)
			where.append(f"{primary('type')} = {params.add(combination_type)}")
		if self.types:
			placeholders = [params.add(value) for value in self.types]
			where.append(f"{primary('type')} IN ({', '.join(placeholders)})")
		naming_series = _list_value(self.filters.get("naming_series"))
		if naming_series:
			self._require_primary_read("naming_series")
			allowed_series = set(naming_series_options())
			if any(value not in allowed_series for value in naming_series):
				frappe.throw(_("Invalid naming series filter"), frappe.ValidationError)
			where.append(f"{primary('naming_series')} IN ({', '.join(params.add(v) for v in naming_series)})")
		for fieldname, key in (("creation", "creation"), ("modified", "modified")):
			start = _date_value(self.filters.get(f"{key}_from"))
			end = _date_value(self.filters.get(f"{key}_to"), end=True)
			if start or end:
				self._require_primary_read(fieldname)
			if start:
				where.append(f"{primary(fieldname)} >= {params.add(start)}")
			if end:
				where.append(f"{primary(fieldname)} < {params.add(end)}")
		if self.filters.get("docstatus") not in (None, ""):
			self._require_primary_read("docstatus")
			try:
				docstatus = int(self.filters["docstatus"])
			except (TypeError, ValueError):
				frappe.throw(_("Invalid record status"), frappe.ValidationError)
			if docstatus not in {0, 1, 2}:
				frappe.throw(_("Invalid record status"), frappe.ValidationError)
			where.append(f"{primary('docstatus')} = {params.add(docstatus)}")

	def _where(self) -> tuple[str, dict[str, Any]]:
		params = _Params()
		where: list[str] = []
		if self.root is not None:
			where.append(self._node_condition(self.root, params))
		if self.filter_root is not None:
			structured = self._structured_group_condition(self.filter_root, params)
			if structured:
				where.append(structured)
		self._advanced_conditions(where, params)
		permission = self._permission(PRIMARY_DOCTYPE)
		if permission:
			where.append(f"({permission})")
		clause = " WHERE " + " AND ".join(f"({condition})" for condition in where) if where else ""
		return clause, params.values

	def _select_columns(self) -> list[str]:
		primary = table_name(PRIMARY_DOCTYPE)
		columns = []
		for fieldname in ("name", "type", "naming_series", "creation", "modified"):
			if fieldname in self._permitted_primary_fields:
				columns.append(f"{primary}.{column_name(fieldname)} AS {column_name(fieldname)}")
		for fieldname in VALUE_FIELDS:
			if fieldname in self._readable_value_fields:
				columns.append(f"{primary}.{column_name(fieldname)} AS {column_name(fieldname)}")
		return columns

	def _order_by(self) -> str:
		sort = [
			(field, direction) for field, direction in self.sort if field in self._permitted_primary_fields
		]
		if not sort and "name" in self._permitted_primary_fields:
			sort = [("name", "asc")]
		return ", ".join(
			f"{qualified_column(PRIMARY_DOCTYPE, field)} {direction.upper()}" for field, direction in sort
		)

	def _attach_values(self, rows: list[dict]) -> list[dict]:
		result = [dict(row) for row in rows]
		links_by_field: dict[str, list[str]] = {field: [] for field in VALUE_FIELDS}
		for row in result:
			for fieldname in VALUE_FIELDS:
				if fieldname not in self._readable_value_fields:
					continue
				link = row.get(fieldname)
				if link:
					links_by_field[fieldname].append(link)

		value_maps: dict[str, dict[str, Any]] = {}
		for fieldname, names in links_by_field.items():
			names = list(dict.fromkeys(str(name) for name in names if name))
			value_maps[fieldname] = {}
			if not names or fieldname not in self._readable_value_fields:
				continue
			doctype, value_field, _value_label, _entry_field = VALUE_FIELDS[fieldname]
			# Selected exports can contain up to 10,000 entries. Keep each
			# specialized lookup bounded just like a normal search page.
			for start in range(0, len(names), 200):
				chunk = names[start : start + 200]
				try:
					records = frappe.get_list(
						doctype,
						fields=["name", value_field],
						filters={"name": ["in", chunk]},
						limit_page_length=len(chunk),
					)
				except frappe.PermissionError:
					# A record-level permission hook may reject a whole batch.
					# Omit that batch rather than exposing its Link IDs or failing
					# the entire search; unrelated database errors still propagate.
					continue
				for record in records or []:
					name = record.get("name")
					if name is None or str(name) not in chunk or value_field not in record:
						continue
					value_maps[fieldname][str(name)] = record.get(value_field)

		for row in result:
			for fieldname in VALUE_FIELDS:
				link = row.get(fieldname)
				row.pop(f"{fieldname}_name", None)
				row.pop(f"{fieldname}_unauthorized", None)
				if fieldname not in self._readable_value_fields:
					# A direct caller may pass a row containing a restricted Link;
					# never echo that identifier back as a value fallback.
					row[fieldname] = None
					if link:
						row[f"{fieldname}_unauthorized"] = True
					continue
				if not link:
					row[fieldname] = None
					continue
				link_key = str(link)
				if link_key in value_maps.get(fieldname, {}):
					row[fieldname] = value_maps[fieldname][link_key]
					row[f"{fieldname}_name"] = link_key
				else:
					row[fieldname] = None
					row[f"{fieldname}_unauthorized"] = True
		return result

	def explain(self) -> list[dict]:
		"""Return the database plan for the filtered search without executing it."""

		where, params = self._where()
		select = f"SELECT {', '.join(self._select_columns())} FROM {table_name(PRIMARY_DOCTYPE)}{where}"
		if getattr(frappe.db, "db_type", None) != "postgres":
			# Identifiers come from Datavault's own field list and values are bound.
			return frappe.db.sql(f"EXPLAIN {select}", params, as_dict=True)  # nosemgrep

		# PostgreSQL's text plan mixes structure with search values in one string.
		# The JSON form keeps them apart, so the caller can drop only the values.
		rows = frappe.db.sql(f"EXPLAIN (FORMAT JSON) {select}", params, as_list=True)  # nosemgrep
		plan = rows[0][0]
		if isinstance(plan, str):
			plan = json.loads(plan)
		return _flatten_plan(plan[0]["Plan"])

	def execute(
		self,
		page: int = 1,
		page_size: int = 25,
		*,
		count_only: bool = False,
		known_total: int | None = None,
	) -> dict:
		page, page_size, offset = validate_pagination(page, page_size)
		if not self.scopes:
			return {
				"total": 0,
				"page": page,
				"page_size": page_size,
				"pages": 0,
				"results": [],
				"mode": self.mode,
				"scopes": [],
				"types": self.types,
				"password_included": True,
			}
		where, params = self._where()
		primary = table_name(PRIMARY_DOCTYPE)
		timeout = getattr(frappe.db, "execution_timeout", None)
		context = timeout(30) if callable(timeout) else nullcontext()
		with context:
			if frappe.db.db_type == "postgres":
				# On large tables PostgreSQL compiles these queries first, which takes far
				# longer than running them. This ends with the current transaction.
				frappe.db.sql("SET LOCAL jit = off")
			if known_total is None:
				# Identifiers come from Datavault's own field list and values are bound.
				count_sql = f"SELECT COUNT(*) FROM {primary}{where}"  # nosemgrep
				count_rows = frappe.db.sql(count_sql, params, as_list=True)
				total = int(count_rows[0][0]) if count_rows else 0
			else:
				total = known_total
			if count_only:
				return {"total": total, "page": page, "page_size": page_size, "results": []}
			page_params = dict(params)
			page_params["datavault_limit"] = page_size
			page_params["datavault_offset"] = offset
			sql = (
				f"SELECT {', '.join(self._select_columns())} FROM {primary}{where} "
				f"ORDER BY {self._order_by()} LIMIT %(datavault_limit)s OFFSET %(datavault_offset)s"
			)
			rows = frappe.db.sql(sql, page_params, as_dict=True)
			attached_rows = self._attach_values(rows)
		return {
			"total": total,
			"page": page,
			"page_size": page_size,
			"pages": (total + page_size - 1) // page_size if total else 0,
			"results": attached_rows,
			"mode": self.mode,
			"scopes": sorted(self.scopes),
			"types": self.types,
			"password_included": True,
		}


def execute_search(
	query: str = "",
	*,
	mode: str = "partial",
	scopes: Any = None,
	types: Any = None,
	filters: dict | None = None,
	include_password: bool = True,
	sort: list[dict[str, str]] | None = None,
	page: int = 1,
	page_size: int = 25,
	exclude_query: str = "",
	root: SearchNode | None = None,
	count_only: bool = False,
	filter_groups: Any = None,
	known_total: int | None = None,
) -> dict:
	"""Execute a parsed or text query with the same server-side safeguards."""

	try:
		if root is None and query and query.strip():
			root = parse_query(query)
		if root is None and exclude_query and exclude_query.strip():
			root = SearchNode("not", children=(parse_query(exclude_query),))
		elif root is not None and exclude_query and exclude_query.strip():
			root = SearchNode(
				"and", children=(root, SearchNode("not", children=(parse_query(exclude_query),)))
			)
	except DatavaultValidationError as exc:
		# Keep parser errors consistent with the other whitelisted API
		# validation errors instead of leaking a ValueError subclass.
		frappe.throw(str(exc), frappe.ValidationError)
	engine = SearchEngine(
		root,
		mode=mode,
		scopes=scopes,
		types=types,
		filters=filters,
		include_password=include_password,
		sort=sort,
		filter_groups=filter_groups,
	)
	return engine.execute(page, page_size, count_only=count_only, known_total=known_total)
