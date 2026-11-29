"""Cross-check the submitted real-run records without a database or model."""
import json
import unittest
from pathlib import Path

RECORDS = Path(__file__).resolve().parents[1] / "demo" / "records"


def events(filename):
    return [json.loads(line) for line in (RECORDS / filename).read_text(encoding="utf-8").splitlines()]


def states_by_endpoint(snapshot):
    return {(node["name"], node["endpoint"]): node["state"] for node in snapshot["nodes"]}


class RecordedAcceptance(unittest.TestCase):
    def test_model_inventory_matches_both_tool_results(self):
        trace = events("inventory.jsonl")
        self.assertEqual(trace[0]["environment"], "configured-cluster")
        calls = {row["id"]: row["name"] for row in trace if row["event"] == "tool_call"}
        results = {row["id"]: row["payload"] for row in trace if row["event"] == "tool_result"}
        self.assertEqual(calls.keys(), results.keys())
        observations = {}
        for call_id, name in calls.items():
            payload = results[call_id]
            self.assertEqual(payload["operation"], name)
            self.assertTrue(payload["ok"])
            observations[name] = payload["result"]

        answer = json.loads(trace[-1]["model_text"])
        self.assertEqual(answer, trace[-1]["verified_facts"])
        self.assertEqual(answer["running"], observations["status"]["running"])
        catalog = observations["nodes"]["nodes"]
        expected = sorted((r["node_name"], r["node_port"]) for r in catalog if r["node_type"] == "D")
        self.assertTrue(expected)
        self.assertEqual(sorted((r["name"], r["port"]) for r in answer["datanodes"]), expected)

    def test_single_dn_drill_restores_the_original_endpoints(self):
        trace = events("mcp.jsonl")
        self.assertEqual(trace[-1]["event"], "pass")
        stop, start = [i for i, row in enumerate(trace) if row["event"] == "native_drill"]
        target = trace[stop]["node"]
        self.assertEqual((trace[stop]["action"], trace[start]["action"], trace[start]["node"]),
                         ("stop", "start", target))
        for i in (stop, start):
            self.assertEqual(trace[i]["counts"], [["1", "1", "0"]])

        def results(rows, name):
            return [row["response"]["result"] for row in rows if row.get("name") == name]

        baseline = states_by_endpoint(results(trace[:stop], "status")[-1])
        stopped = results(trace[stop:start], "status")[0]
        self.assertEqual(stopped["state"], "degraded")
        rows = results(trace[stop:start], "nodes")[0]["nodes"]
        dn, = [r for r in rows if r["node_name"] == target and r["node_type"] == "D"]
        endpoint = (target, f'{dn["node_host"]}:{dn["node_port"]}')
        self.assertEqual(baseline[endpoint], "running")
        expected = baseline.copy()
        expected[endpoint] = "stopped"
        self.assertEqual(states_by_endpoint(stopped), expected)
        self.assertEqual(states_by_endpoint(results(trace[start:], "status")[0]), baseline)
        self.assertIn({"event": "restored", "node": target, "direct_sql": 1}, trace[start:])

    def test_restart_preserves_every_recorded_key_and_detects_refused_grant(self):
        text = (RECORDS / "cli.log").read_text(encoding="utf-8")
        self.assertEqual(text.splitlines()[-1], "OK")
        # unittest prints a test label on the same line as its first JSON event.
        trace = [json.loads(line[line.index("{"):]) for line in text.splitlines()
                 if line.startswith("{") or " ... {" in line]
        stop, start = [i for i, row in enumerate(trace)
                       if row.get("request", {}).get("operation") in ("stop", "start")]
        self.assertEqual([trace[i]["response"]["result"]["status"]["state"] for i in (stop, start)],
                         ["stopped", "running"])
        before, = [row["keys_by_node_id"] for row in trace[:stop] if "keys_by_node_id" in row]
        after, = [row["keys_by_node_id"] for row in trace[start:] if "keys_by_node_id" in row]
        self.assertEqual(before, after)
        self.assertGreaterEqual(len(before), 2)
        self.assertEqual(sorted(key for keys in before.values() for key in keys), list(range(1, 17)))

        denied, = [row for row in trace if row.get("response", {}).get("error", {}).get("code") == "privilege"]
        self.assertEqual(denied["request"]["operation"], "grant")
        self.assertEqual(denied["exit"], 4)
        self.assertEqual(denied["response"]["error"]["details"], {"native_exit": 0, "sqlstate": "01007"})
        args = denied["request"]["arguments"].copy()
        del args["apply"]
        checks = [row["response"]["result"]["effective"] for row in trace[trace.index(denied)+1:]
                  if row.get("request") == {"operation": "privilege-check", "arguments": args}]
        self.assertEqual(checks, [False])

    def test_mcp_maintenance_and_model_diagnosis(self):
        trace = events("maintenance.jsonl")
        self.assertEqual(trace[-1]["event"], "pass")
        changes = [r for r in trace if r.get("name") in ("start", "stop")]
        self.assertEqual([(r["name"], r["response"]["result"]["mode"]) for r in changes],
                         [("stop", "preview"), ("stop", "applied"), ("stop", "unchanged"), ("start", "applied")])
        target = changes[0]["arguments"]["node"]
        self.assertTrue(all(r["arguments"]["node"] == target for r in changes))
        before, down, after = [r["response"]["result"] for r in trace if r.get("name") == "inspect"]
        self.assertEqual(before, after)
        stopped, = [r for r in down["nodes"] if r["state"] == "stopped"]
        self.assertEqual((stopped["name"], stopped["sources"]), (target, ["control", "catalog"]))
        self.assertIn({"event": "restored", "node": target, "direct_sql": 1}, trace)

        diagnosis = events("incident.jsonl")
        self.assertEqual(diagnosis[0]["environment"], "configured-cluster")
        observations = [r["payload"]["result"] for r in diagnosis if r["event"] == "tool_result"
                        and r["payload"].get("operation") == "inspect" and r["payload"]["ok"]]
        state = observations[-1]
        report = diagnosis[-1]
        self.assertEqual(json.loads(report["model_text"]), report["verified_facts"])
        self.assertEqual(report["verified_facts"]["state"], state["sources"]["control"]["state"])
        affected = [r for r in state["nodes"] if r["state"] == "stopped"]
        self.assertEqual(report["verified_facts"]["stopped_names"], [r["name"] for r in affected])
        self.assertEqual(report["node_evidence"], [{"name": r["name"], "endpoint": r["endpoint"],
                         "catalog_match": "catalog" in r["sources"]} for r in affected])
        self.assertEqual(affected, [stopped])

    def test_cross_dn_aggregates_agree_with_point_reads_on_both_sides_of_restart(self):
        text = (RECORDS / "acceptance.log").read_text(encoding="utf-8")
        self.assertEqual(text.splitlines()[-1], "OK")
        trace = [json.loads(line[line.index("{"):]) for line in text.splitlines()
                 if line.startswith("{") or " ... {" in line]
        restart, = [i for i, r in enumerate(trace) if r.get("request", {}).get("operation") == "start"]
        counts = []
        for rows in (trace[:restart], trace[restart:]):
            points, = [r["keys_by_node_id"] for r in rows if "keys_by_node_id" in r]
            aggregate, = [r for r in rows if "GROUP BY xc_node_id" in r.get("sql", "")]
            grouped = {node: int(n) for node, n in (s.split("|") for s in aggregate["stdout"].splitlines())}
            self.assertEqual(grouped, {node: len(keys) for node, keys in points.items()})
            self.assertEqual(sum(grouped.values()), 16)
            counts.append(grouped)
        self.assertEqual(counts[0], counts[1])
        self.assertTrue(any(r.get("sql", "").startswith("CLEAN CONNECTION TO ALL FOR DATABASE") for r in trace))

    def test_real_cn_outage_preserves_unknown_catalog_match(self):
        trace = events("incident-cn.jsonl")
        report, = [r["payload"]["result"] for r in trace if r["event"] == "tool_result"
                   and r["payload"]["operation"] == "inspect" and r["payload"]["ok"]]
        self.assertFalse(report["sources"]["catalog"]["ok"])
        self.assertTrue(report["sources"]["control"]["ok"])
        stopped, = [r for r in report["nodes"] if r["state"] == "stopped"]
        answer = trace[-1]
        self.assertEqual(answer["verified_facts"], {"state": "degraded", "stopped_names": [stopped["name"]]})
        self.assertEqual(json.loads(answer["model_text"]), answer["verified_facts"])
        self.assertEqual(answer["node_evidence"], [{"name": stopped["name"], "endpoint": stopped["endpoint"],
                                                    "catalog_match": None}])
