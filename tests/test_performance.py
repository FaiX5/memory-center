"""Batch I: resource gate policy tests."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from memory_center import performance as perf  # noqa: E402


class PerformanceTests(unittest.TestCase):
    def test_default_policy_blocks_automatic_ops(self) -> None:
        result = perf.evaluate(0.2, 20.0, None)
        self.assertFalse(result["ok"])
        self.assertFalse(result["policy_ok"])
        self.assertTrue(result["resource_ok"])
        self.assertTrue(any("automatic memory operations are disabled" in r for r in result["reasons"]))

    def test_allow_with_headroom_is_ok(self) -> None:
        limits = {**perf.DEFAULT_LIMITS, "auto_memory_ops": "allow"}
        result = perf.evaluate(0.2, 20.0, limits)
        self.assertTrue(result["ok"])
        self.assertTrue(result["policy_ok"])
        self.assertTrue(result["resource_ok"])

    def test_high_load_blocks(self) -> None:
        limits = {**perf.DEFAULT_LIMITS, "auto_memory_ops": "allow"}
        result = perf.evaluate(99.0, 20.0, limits)
        self.assertFalse(result["ok"])
        self.assertFalse(result["resource_ok"])

    def test_high_memory_blocks(self) -> None:
        limits = {**perf.DEFAULT_LIMITS, "auto_memory_ops": "allow"}
        result = perf.evaluate(0.2, 99.0, limits)
        self.assertFalse(result["ok"])
        self.assertFalse(result["resource_ok"])

    def test_archive_indexing_blocks(self) -> None:
        limits = {
            **perf.DEFAULT_LIMITS,
            "auto_memory_ops": "allow",
            "index_archives": True,
        }
        result = perf.evaluate(0.2, 20.0, limits)
        self.assertFalse(result["ok"])
        self.assertFalse(result["policy_ok"])

    def test_current_usage_is_readable(self) -> None:
        usage = perf.current_usage()
        self.assertIn("load1", usage)
        self.assertIn("memory_used_pct", usage)
        self.assertGreaterEqual(usage["memory_used_pct"], 0.0)
        self.assertLessEqual(usage["memory_used_pct"], 100.0)


if __name__ == "__main__":
    unittest.main()