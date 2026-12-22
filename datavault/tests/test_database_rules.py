"""Keep engine-specific code in the two modules meant for it. Needs no bench."""

import re
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
ALLOWED = {"database.py", "search/indexes.py"}
RULES = {
	"engine check": r"db_type|is_postgres\(|is_mariadb\(|multisql",
	"engine-specific function": r"(?i)\b(?:ifnull|group_concat|string_agg|date_format|to_char|str_to_date"
	r"|find_in_set|json_extract|json_unquote|regexp_replace|last_insert_id|unix_timestamp)\s*\(",
	"engine-specific statement": r"\b(?:ON DUPLICATE KEY|ON CONFLICT|REPLACE INTO|INSERT IGNORE|RETURNING"
	r"|ILIKE|SET LOCAL|STRAIGHT_JOIN|FORCE INDEX|SHOW (?:TABLES|COLUMNS|INDEX)|FOR UPDATE)\b",
	"raw SQL": r"\bdb\.(?:sql|sql_ddl|sql_list)\b",
	"driver import": r"^\s*(?:import|from)\s+(?:psycopg2|pymysql|MySQLdb|mariadb)\b",
}
EXCEPTIONS = {
	# It reports the engine, and may not run MariaDB's committing ANALYZE TABLE.
	("benchmark.py", "engine check"),
	("benchmark.py", "raw SQL"),
	# Searches are built from the functions in database.py.
	("search/engine.py", "raw SQL"),
}


def violations(source: str) -> list[str]:
	return [name for name, pattern in RULES.items() if re.search(pattern, source, re.MULTILINE)]


class DatabaseRulesTests(unittest.TestCase):
	def test_engine_specific_code_stays_in_the_database_modules(self):
		found = []
		for path in sorted(APP.rglob("*.py")):
			relative = path.relative_to(APP).as_posix()
			if relative in ALLOWED or relative.startswith("tests/"):
				continue
			found += [
				(relative, name)
				for name in violations(path.read_text(encoding="utf-8"))
				if (relative, name) not in EXCEPTIONS
			]
		self.assertEqual(found, [])

	def test_the_rules_recognize_what_they_forbid(self):
		for source, name in (
			('if frappe.db.db_type == "postgres":', "engine check"),
			('"SELECT IFNULL(name, 1)"', "engine-specific function"),
			('"INSERT INTO x ON DUPLICATE KEY UPDATE"', "engine-specific statement"),
			('frappe.db.sql("SELECT 1")', "raw SQL"),
			("import psycopg2", "driver import"),
		):
			with self.subTest(source=source):
				self.assertIn(name, violations(source))


if __name__ == "__main__":
	unittest.main()
