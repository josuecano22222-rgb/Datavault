"""Safe parser for Datavault's structured search expressions.

The parser intentionally does not evaluate queries or interpolate values into SQL.
It produces a small AST consumed by the database engine.  Error messages never
contain the query or a term value because a term can be a password.
"""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from typing import TypeAlias

from datavault.datavault_config import (
	FIELD_ALIASES,
	MAX_QUERY_LENGTH,
	MAX_QUERY_TERMS,
	DatavaultValidationError,
	is_storable,
)
from datavault.translation import _


class SearchQueryError(DatavaultValidationError):
	"""Raised for malformed search expressions without echoing user input."""


@dataclass(frozen=True)
class Token:
	value: str
	# True when any part was quoted or escaped, so the text is never an operator.
	quoted: bool = False
	# Position of the first colon that was neither quoted nor escaped.
	separator: int | None = None


@dataclass(frozen=True)
class SearchNode:
	kind: str  # term, and, or, not
	field: str | None = None
	value: str = ""
	children: tuple[SearchNode, ...] = ()


Node: TypeAlias = SearchNode


_FIELD_LIKE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]*$")
_URL_SCHEMES = frozenset({"http", "https", "ftp", "mailto", "sftp", "ssh"})
_BOOLEAN = frozenset({"AND", "OR", "NOT"})


def _tokenize(text: str) -> list[Token]:
	"""Tokenize quotes, parentheses, and Boolean operators without evaluating them."""

	tokens: list[Token] = []
	index = 0
	length = len(text)
	while index < length:
		char = text[index]
		if char.isspace():
			index += 1
			continue
		if char in "()":
			tokens.append(Token(char))
			index += 1
			continue

		value: list[str] = []
		quoted = False
		separator: int | None = None
		while index < length and not text[index].isspace() and text[index] not in "()":
			char = text[index]
			if char in "\"'":
				quote = char
				quoted = True
				index += 1
				closed = False
				while index < length:
					char = text[index]
					if char == "\\":
						index += 1
						if index >= length:
							raise SearchQueryError(_("The search expression contains an incomplete escape"))
						value.append(text[index])
						index += 1
						continue
					if char == quote:
						index += 1
						closed = True
						break
					value.append(char)
					index += 1
				if not closed:
					raise SearchQueryError(_("The search expression contains an unclosed quote"))
				continue
			if char == "\\":
				quoted = True
				index += 1
				if index >= length:
					raise SearchQueryError(_("The search expression contains an incomplete escape"))
				value.append(text[index])
				index += 1
				continue
			if char == ":" and separator is None:
				separator = len(value)
			value.append(char)
			index += 1
		tokens.append(Token("".join(value), quoted=quoted, separator=separator))
	return tokens


def _is_parenthesis(token: Token | None, parenthesis: str) -> bool:
	return bool(token and not token.quoted and token.value == parenthesis)


def _is_ip_address(value: str) -> bool:
	try:
		ipaddress.ip_address(value)
	except ValueError:
		return False
	return True


def _is_boolean(token: Token | None, operator: str) -> bool:
	return bool(token and not token.quoted and token.value.upper() == operator)


def _starts_unary(token: Token | None) -> bool:
	if token is None or _is_parenthesis(token, ")"):
		return False
	if not token.quoted and token.value.upper() in {"AND", "OR"}:
		return False
	return True


class QueryParser:
	def __init__(self, text: str):
		if not isinstance(text, str) or not text.strip():
			raise SearchQueryError(_("Enter a search expression"))
		if not is_storable(text):
			raise SearchQueryError(_("The search text contains a character that cannot be stored"))
		if len(text) > MAX_QUERY_LENGTH:
			raise SearchQueryError(_("The search expression is too long"))
		self.tokens = _tokenize(text)
		if not self.tokens:
			raise SearchQueryError(_("Enter a search expression"))
		if len(self.tokens) > MAX_QUERY_TERMS * 3:
			raise SearchQueryError(_("The search expression contains too many terms"))
		self.position = 0
		self.term_count = 0

	def peek(self) -> Token | None:
		return self.tokens[self.position] if self.position < len(self.tokens) else None

	def take(self) -> Token:
		token = self.peek()
		if token is None:
			raise SearchQueryError(_("The search expression is incomplete"))
		self.position += 1
		return token

	def parse(self) -> SearchNode:
		root = self.parse_or()
		if self.peek() is not None:
			if _is_parenthesis(self.peek(), ")"):
				raise SearchQueryError(_("The search expression has an unmatched closing parenthesis"))
			raise SearchQueryError(_("The search expression could not be parsed"))
		return root

	def parse_or(self) -> SearchNode:
		nodes = [self.parse_and()]
		while _is_boolean(self.peek(), "OR"):
			self.take()
			if not _starts_unary(self.peek()):
				raise SearchQueryError(_("OR must be followed by a search term"))
			nodes.append(self.parse_and())
		return nodes[0] if len(nodes) == 1 else SearchNode("or", children=tuple(nodes))

	def parse_and(self) -> SearchNode:
		nodes = [self.parse_unary()]
		while True:
			if _is_boolean(self.peek(), "AND"):
				self.take()
				if not _starts_unary(self.peek()):
					raise SearchQueryError(_("AND must be followed by a search term"))
				nodes.append(self.parse_unary())
				continue
			# Adjacent terms are an implicit AND, which makes multi-term search
			# useful without requiring users to repeat AND.
			if _starts_unary(self.peek()):
				nodes.append(self.parse_unary())
				continue
			break
		return nodes[0] if len(nodes) == 1 else SearchNode("and", children=tuple(nodes))

	def parse_unary(self) -> SearchNode:
		if _is_boolean(self.peek(), "NOT"):
			self.take()
			if not _starts_unary(self.peek()):
				raise SearchQueryError(_("NOT must be followed by a search term"))
			return SearchNode("not", children=(self.parse_unary(),))
		return self.parse_primary()

	def parse_primary(self) -> SearchNode:
		token = self.peek()
		if token is None:
			raise SearchQueryError(_("The search expression is incomplete"))
		if _is_parenthesis(token, "("):
			self.take()
			node = self.parse_or()
			if not _is_parenthesis(self.peek(), ")"):
				raise SearchQueryError(_("The search expression has an unmatched opening parenthesis"))
			self.take()
			return node
		if _is_parenthesis(token, ")") or (not token.quoted and token.value.upper() in _BOOLEAN):
			raise SearchQueryError(_("A search term was expected"))
		self.take()
		return self.make_term(token)

	def make_term(self, token: Token) -> SearchNode:
		self.term_count += 1
		if self.term_count > MAX_QUERY_TERMS:
			raise SearchQueryError(_("The search expression contains too many terms"))
		raw = token.value
		if not raw:
			raise SearchQueryError(_("Search terms cannot be empty"))
		field = None
		value = raw
		# Only an unquoted colon separates a field from its value.  A bare IPv6
		# address also contains colons but is a value, not a field operator.
		if token.separator is not None and not _is_ip_address(raw):
			prefix, possible_value = raw[: token.separator], raw[token.separator + 1 :]
			alias = prefix.strip().lower()
			if alias in FIELD_ALIASES:
				field = FIELD_ALIASES[alias]
				value = possible_value
			elif _FIELD_LIKE.match(prefix) and "://" not in raw and alias not in _URL_SCHEMES:
				raise SearchQueryError(_("The search expression contains an unknown field operator"))
		if not value.strip():
			raise SearchQueryError(_("A field operator must be followed by a value"))
		# Unquoted text cannot contain whitespace, so any that remains was typed
		# deliberately inside quotes and is part of the value.
		return SearchNode("term", field=field, value=value)


def parse_query(text: str) -> SearchNode:
	"""Parse a query and return its AST."""

	return QueryParser(text).parse()


def iter_terms(node: SearchNode):
	"""Yield all leaf terms in an AST."""

	if node.kind == "term":
		yield node
	else:
		for child in node.children:
			yield from iter_terms(child)


def query_fields(node: SearchNode) -> set[str]:
	return {term.field for term in iter_terms(node) if term.field}


def query_has_boolean(node: SearchNode) -> bool:
	return node.kind in {"and", "or", "not"} or any(query_has_boolean(child) for child in node.children)
