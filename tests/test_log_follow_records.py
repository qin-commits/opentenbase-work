"""Verify real CN byte witnesses, saved checkpoints, and the controlled read-volume experiment."""
import copy
import json
import sys
import unittest

from harness import ROOT

sys.path.insert(0,str(ROOT/"demo"))
from benchmark_logs import benchmark
from build_log_follow import BENCHMARK, RECORD, build, reconcile


class LogEvidence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.trace = [json.loads(l) for l in RECORD.read_text(encoding="utf-8").splitlines()]

    def test_native_warnings_and_rendered_report(self):
        warnings = [r for r in self.trace if r["event"]=="warning"]
        self.assertEqual([r["number"] for r in warnings],[1,2,3])
        for row in warnings:
            self.assertIn("RAISE WARNING",row["statement"])
            self.assertNotIn(self.trace[0]["marker"],row["statement"])
        self.assertTrue(self.trace[-1]["rotated"])
        bench = json.loads(BENCHMARK.read_text(encoding="utf-8"))
        self.assertEqual(build(self.trace,bench),(ROOT/"demo/日志续读.html").read_text(encoding="utf-8"))

    def test_changed_cursor_byte_evidence_or_acknowledgement_fails(self):
        for change in ("bytes","resume","stale","checkpoint"):
            with self.subTest(change=change):
                trace = copy.deepcopy(self.trace)
                if change=="bytes":
                    row = next(r for r in trace if r["event"]=="bytes")
                    row["raw_base64"] = "Cg=="
                elif change=="checkpoint":
                    row = next(r for r in trace if r["event"]=="consumer" and r["stage"]=="stale")
                    row["checkpoint"]["cursor"] = "begin"
                else:
                    row = next(r for r in trace if r["event"]=="page" and r["stage"]==change)
                    if change=="stale":
                        row["result"]["next_cursor"] = "begin"
                    else:
                        row["arguments"]["cursor"] = "end"
                with self.assertRaises(ValueError):
                    reconcile(trace)

    def test_reproduce_read_volume_and_warning_counts(self):
        actual = benchmark()
        self.assertEqual(actual,json.loads(BENCHMARK.read_text(encoding="utf-8")))
        self.assertEqual(actual["all_polls"]["log-follow"]["returned_lines"],actual["injected_warnings"])
        self.assertLess(actual["idle"]["log-follow"]["read_bytes"],actual["idle_polls"]*1024)
        self.assertGreaterEqual(actual["idle"]["logs"]["read_bytes"],actual["idle_polls"]*1048576)
