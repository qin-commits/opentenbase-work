"""Reconcile both new live acceptance transcripts and rebuild the submitted offline page."""
import json
import sys
import unittest

from harness import ROOT

sys.path.insert(0, str(ROOT / "demo"))
from build_placement import read_events, render

RECORDS = ROOT / "demo/records"


class PlacementAcceptance(unittest.TestCase):
    def test_recorded_page_and_independent_model_call(self):
        events = read_events(RECORDS / "placement.jsonl")
        self.assertEqual((ROOT / "demo/分片落点.html").read_text(encoding="utf-8"), render(events))
        trace = [r for _, r in events]
        sessions = [i for i, r in enumerate(trace) if r["event"] == "session"]
        self.assertEqual(len(sessions), 3)
        conditions = []
        for start, stop in zip(sessions, sessions[1:] + [len(trace)]):
            session = trace[start]
            self.assertEqual(session["environment"], "configured-cluster")
            self.assertNotIn("table-create", session["tools"])
            segment = trace[start + 1:stop]
            answer, = [r for r in segment if r["event"] == "answer"]
            calls = {r["id"] for r in segment if r["event"] == "tool_call" and r["name"] == "table-placement"}
            replies = [r for r in segment if r["event"] == "tool_result" and r["id"] in calls and r["payload"]["ok"]]
            self.assertTrue(replies)
            observation = replies[-1]["payload"]["result"]
            admin = [r["response"]["result"] for r in trace[:start] if r.get("name") == "table-placement"
                     and r["event"] == "mcp"][-1]
            self.assertEqual(observation, admin)
            ids = total = None
            if admin["status"] == "counted":
                rows = admin["nodes"]
                total = sum(n["rows"] for n in rows)
                largest = max(n["rows"] for n in rows)
                ids = sorted(n["node_id"] for n in rows if largest and n["rows"] == largest)
                if total:
                    self.assertGreater(len([n for n in rows if n["rows"]]), 1)
            facts = json.loads(answer["model_text"])
            self.assertEqual(facts, answer["verified_facts"])
            self.assertEqual(facts, {"status": admin["status"], "total_rows": total, "largest_node_ids": ids})
            conditions.append((admin["status"], total))
            self.assertIn({"event": "cleanup", "database": admin["database"]}, trace)
        self.assertEqual(conditions, [("counted", 0), ("counted", 23), ("unsupported", None)])

    def test_cycle_and_grant_revoke_against_actual_native_responses(self):
        lines = (RECORDS / "placement-cycle.log").read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines[-1], "OK")
        trace = [json.loads(line[line.index("{"):]) for line in lines if line.startswith("{") or " ... {" in line]
        placements = [(i, r["response"]) for i, r in enumerate(trace)
                      if r.get("request", {}).get("operation") == "table-placement"]
        restart, = [i for i, r in enumerate(trace) if r.get("request", {}).get("operation") == "start"]
        before, after = [(i, r["result"]) for i, r in placements if r["ok"] and r["result"]["total_rows"]]
        self.assertLess(before[0], restart)
        self.assertLess(restart, after[0])
        self.assertEqual(before[1], after[1])
        for index, result in (before, after):
            point_reads = [r["keys_by_node_id"] for r in trace[:index] if "keys_by_node_id" in r][-1]
            self.assertEqual({int(k): len(keys) for k, keys in point_reads.items()},
                             {n["node_id"]: n["rows"] for n in result["nodes"] if n["rows"]})
        self.assertEqual(before[1]["total_rows"], 16)
        denied, = [r for _, r in placements if not r["ok"]]
        self.assertEqual(denied["error"]["details"]["sqlstate"], "42501")
