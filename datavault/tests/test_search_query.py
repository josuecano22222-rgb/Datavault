import unittest

from datavault.search_query import SearchQueryError, iter_terms, parse_query


class SearchQueryTests(unittest.TestCase):
	def test_field_operators_and_quoted_values(self):
		root = parse_query('email:"foo bar" AND username:administrator')
		terms = list(iter_terms(root))
		self.assertEqual(
			[(term.field, term.value) for term in terms],
			[("email_address", "foo bar"), ("username", "administrator")],
		)

	def test_implicit_multi_term_and_boolean_group(self):
		root = parse_query("email:foo bar OR NOT (phone:123 AND ip:192.0.2.1)")
		self.assertEqual(root.kind, "or")
		self.assertEqual(len(list(iter_terms(root))), 4)

	def test_url_scheme_is_not_mistaken_for_field_operator(self):
		root = parse_query("url:https://example.com/login")
		self.assertEqual(next(iter_terms(root)).field, "url_name")
		root = parse_query("https://example.com/login")
		self.assertIsNone(next(iter_terms(root)).field)

	def test_malformed_expressions_are_rejected(self):
		for query in (
			"email:",
			"bogus:value",
			"(email:foo",
			"email:foo AND",
			"email:foo OR",
			"NOT",
			'email:"unterminated',
		):
			with self.subTest(query=query), self.assertRaises(SearchQueryError):
				parse_query(query)

	def test_errors_do_not_echo_secret_values(self):
		with self.assertRaises(SearchQueryError) as raised:
			parse_query("passwordx:do-not-echo-this")
		self.assertNotIn("do-not-echo-this", str(raised.exception))

	def test_term_limit_is_enforced(self):
		with self.assertRaises(SearchQueryError):
			parse_query(" ".join(f"username:user{index}" for index in range(51)))


if __name__ == "__main__":
	unittest.main()
