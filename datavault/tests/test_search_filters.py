import unittest

from datavault.datavault_config import VALUE_FIELDS
from datavault.search.filters import (
	FilterValidationError,
	filter_field_definitions,
	operators_for_kind,
	parse_filter_groups,
)


class StructuredFilterTests(unittest.TestCase):
	def test_nested_groups_and_field_aliases(self):
		root = parse_filter_groups(
			{
				"match": "any",
				"conditions": [{"field": "email", "operator": "contains", "value": "example"}],
				"groups": [
					{
						"match": "all",
						"negate": True,
						"conditions": [
							{"field": "type", "operator": "in", "value": ["USERNAME_PASSWORD"]},
							{
								"field": "created",
								"operator": "between",
								"value": ["2026-01-01", "2026-12-31"],
							},
						],
					}
				],
			}
		)
		self.assertEqual(root.match, "any")
		self.assertEqual(root.conditions[0].field, "email_address")
		self.assertTrue(root.groups[0].negate)
		self.assertEqual(root.groups[0].conditions[1].field, "creation")

	def test_empty_groups_are_ignored(self):
		self.assertIsNone(parse_filter_groups({"conditions": [], "groups": [{"conditions": []}]}))
		root = parse_filter_groups({"conditions": [{"field": "username", "operator": "is_not_empty"}]})
		self.assertEqual(root.conditions[0].operator, "is_not_empty")

	def test_multi_value_and_status_filters(self):
		root = parse_filter_groups(
			{
				"conditions": [
					{"field": "docstatus", "operator": "in", "value": [0, "2"]},
					{"field": "username", "operator": "in", "value": "alice, bob"},
				]
			}
		)
		self.assertEqual(root.conditions[0].value, ("0", "2"))
		self.assertEqual(root.conditions[1].value, ("alice", "bob"))

	def test_invalid_values_do_not_echo_secrets(self):
		secret = "do-not-echo-this-password"
		for raw in (
			{"field": "password", "operator": "contains"},
			{"field": "unknown_field", "operator": "exact", "value": secret},
			{"field": "username", "operator": "unsupported", "value": secret},
			{"field": "creation", "operator": "between", "value": [secret, "2026-01-01"]},
		):
			with self.subTest(raw=raw), self.assertRaises(FilterValidationError) as raised:
				parse_filter_groups({"conditions": [raw]})
			self.assertNotIn(secret, str(raised.exception))

	def test_invalid_type_and_status_are_rejected(self):
		for condition in (
			{"field": "type", "operator": "exact", "value": "NOT_A_TYPE"},
			{"field": "docstatus", "operator": "exact", "value": "9"},
		):
			with self.subTest(condition=condition), self.assertRaises(FilterValidationError):
				parse_filter_groups({"conditions": [condition]})

	def test_nesting_condition_and_value_limits(self):
		deep = {"conditions": [{"field": "username", "operator": "exact", "value": "x"}]}
		for _ in range(7):
			deep = {"groups": [deep]}
		with self.assertRaises(FilterValidationError):
			parse_filter_groups(deep)
		with self.assertRaises(FilterValidationError):
			parse_filter_groups(
				{
					"conditions": [
						{"field": "username", "operator": "in", "value": [str(i) for i in range(201)]}
					]
				}
			)
		with self.assertRaises(FilterValidationError):
			parse_filter_groups(
				{
					"conditions": [
						{"field": "username", "operator": "exact", "value": str(i)} for i in range(101)
					]
				}
			)

	def test_password_whitespace_and_malformed_containers(self):
		root = parse_filter_groups(
			{"conditions": [{"field": "password", "operator": "exact", "value": "  secret  "}]}
		)
		self.assertEqual(root.conditions[0].value, "  secret  ")
		for raw in (
			{"conditions": "not-a-list"},
			{"groups": {"not": "a-list"}},
			{"conditions": [{"field": "creation", "operator": "between", "value": ["2026-01-01"]}]},
		):
			with self.subTest(raw=raw), self.assertRaises(FilterValidationError):
				parse_filter_groups(raw)
		with self.assertRaises(FilterValidationError):
			parse_filter_groups(" " * 100001)

	def test_filter_metadata_covers_every_value_field(self):
		fields = {field["fieldname"]: field for field in filter_field_definitions()}
		self.assertTrue(set(VALUE_FIELDS).issubset(fields))
		self.assertEqual(fields["creation"]["kind"], "date")
		self.assertEqual(fields["docstatus"]["kind"], "status")
		self.assertIn("between", operators_for_kind("date"))


if __name__ == "__main__":
	unittest.main()
