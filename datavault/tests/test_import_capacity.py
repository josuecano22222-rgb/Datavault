"""Tests for how many import lanes a server may run.

No Frappe and no bench: the probes are pure functions over the files a container
publishes, and the plan is arithmetic over a capacity dictionary. That is deliberate —
this is the code that decides whether a production site is asked to spare four database
connections or sixteen, so it is tested by feeding it the machines it will meet.
"""

from __future__ import annotations

import unittest

from datavault.import_capacity import (
	DB_CONNECTION_HEADROOM,
	DEFAULT_LANE_CEILING,
	MAX_LANES,
	cgroup_cpu_limit,
	cpu_cores,
	memory_available_mb,
	plan,
)


def _reader(files):
	return lambda path: files.get(path)


class CgroupTests(unittest.TestCase):
	def test_a_v2_quota_becomes_cores(self):
		read = _reader({"/sys/fs/cgroup/cpu.max": "250000 100000\n"})
		self.assertEqual(cgroup_cpu_limit(read), 2.5)

	def test_an_unlimited_v2_quota_is_no_limit(self):
		read = _reader({"/sys/fs/cgroup/cpu.max": "max 100000"})
		self.assertIsNone(cgroup_cpu_limit(read))

	def test_a_v1_quota_is_read_from_two_files(self):
		read = _reader(
			{
				"/sys/fs/cgroup/cpu/cpu.cfs_quota_us": "300000",
				"/sys/fs/cgroup/cpu/cpu.cfs_period_us": "100000",
			}
		)
		self.assertEqual(cgroup_cpu_limit(read), 3.0)

	def test_a_missing_control_file_is_no_limit(self):
		self.assertIsNone(cgroup_cpu_limit(_reader({})))

	def test_cpu_cores_never_returns_zero(self):
		self.assertGreaterEqual(cpu_cores(_reader({})), 1)

	def test_a_quota_caps_the_core_count(self):
		read = _reader({"/sys/fs/cgroup/cpu.max": "100000 100000"})
		self.assertEqual(cpu_cores(read), 1)


class MemoryTests(unittest.TestCase):
	def test_mem_available_is_read_in_megabytes(self):
		read = _reader({"/proc/meminfo": "MemTotal: 16384000 kB\nMemAvailable: 4096000 kB\n"})
		self.assertEqual(memory_available_mb(read), 4000)

	def test_a_cgroup_limit_caps_what_meminfo_reports(self):
		read = _reader(
			{
				"/proc/meminfo": "MemAvailable: 16000000 kB\n",
				"/sys/fs/cgroup/memory.max": str(2 * 1024**3),
				"/sys/fs/cgroup/memory.current": str(1 * 1024**3),
			}
		)
		# 2 GB allowed, 1 GB in use: 1 GB is the honest answer, not 15 GB.
		self.assertEqual(memory_available_mb(read), 1024)

	def test_an_unknown_machine_reports_unknown(self):
		self.assertIsNone(memory_available_mb(_reader({})))


class PlanTests(unittest.TestCase):
	def _capacity(self, cores=8, memory=32000, free=40, limit=151):
		return {
			"cpu_cores": cores,
			"memory_available_mb": memory,
			"database": {"engine": "mariadb", "limit": limit, "in_use": limit - free, "free": free},
		}

	def test_the_smallest_ceiling_wins(self):
		result = plan(self._capacity(cores=16, memory=32000, free=40))
		# Eight is the default ceiling even though 16 cores and 40 connections allow more.
		self.assertEqual(result["lanes"], DEFAULT_LANE_CEILING)
		self.assertEqual(result["binding"], "ceiling")
		self.assertIn("ceiling", result["reasons"][0])

	def test_a_small_server_gets_one_lane_per_core(self):
		result = plan(self._capacity(cores=2, memory=4000, free=20))
		self.assertEqual((result["lanes"], result["binding"]), (2, "cpu"))

	def test_memory_can_be_the_binding_ceiling(self):
		result = plan(self._capacity(cores=16, memory=600, free=40), ceiling=MAX_LANES)
		self.assertEqual(result["binding"], "memory")
		self.assertGreaterEqual(result["lanes"], 1)

	def test_the_database_connections_can_be_the_binding_ceiling(self):
		free = DB_CONNECTION_HEADROOM + 3
		result = plan(self._capacity(cores=32, memory=64000, free=free), ceiling=MAX_LANES)
		self.assertEqual(result["binding"], "connections")
		self.assertEqual(result["lanes"], 3)

	def test_a_site_without_spare_connections_runs_one_lane(self):
		result = plan(self._capacity(cores=32, memory=64000, free=1), ceiling=MAX_LANES)
		self.assertEqual(result["lanes"], 1)
		self.assertIn("no room", result["reasons"][0])

	def test_unknown_probes_do_not_constrain_the_plan(self):
		result = plan({"cpu_cores": 4, "memory_available_mb": None, "database": {"free": None}})
		self.assertEqual(result["lanes"], 4)

	def test_a_requested_count_is_honoured_above_the_suggestion(self):
		result = plan(self._capacity(cores=2, memory=2000, free=8), requested=6)
		self.assertEqual((result["lanes"], result["auto"]), (6, False))
		self.assertTrue(any("contend" in reason for reason in result["reasons"]))

	def test_a_requested_count_is_clamped_to_the_maximum(self):
		result = plan(self._capacity(cores=32, memory=64000, free=200), requested=99)
		self.assertEqual(result["lanes"], MAX_LANES)
		self.assertIn("maximum", result["reasons"][0])

	def test_every_ceiling_is_reported_with_its_reason(self):
		result = plan(self._capacity())
		names = [limit["name"] for limit in result["limits"]]
		self.assertEqual(names, ["cpu", "memory", "connections", "ceiling"])
		self.assertTrue(all(limit["reason"] for limit in result["limits"]))
		self.assertEqual(result["suggested"], min(limit["lanes"] for limit in result["limits"]))

	def test_the_default_ceiling_cannot_exceed_the_hard_maximum(self):
		result = plan(self._capacity(cores=64, memory=128000, free=300), ceiling=99)
		self.assertEqual(result["ceiling"], MAX_LANES)
		self.assertEqual(result["lanes"], MAX_LANES)


if __name__ == "__main__":
	unittest.main()
