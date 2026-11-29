import asyncio
import io
import json
import sys
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import patch
from importlib.util import find_spec

from harness import ROOT, Sandbox

if find_spec("mcp"):
    sys.path.insert(0, str(ROOT / "demo"))
    from agent import check_inventory, check_incident, check_placement, placement_schema, stopped_evidence, incident_schema, conversation


@unittest.skipUnless(find_spec("mcp"), "optional MCP SDK")
class EvidenceTest(unittest.TestCase):
    def test_agent_answer_requires_exact_facts_from_both_sources(self):
        evidence = {"status":{"running":4}, "nodes":{"nodes":[
            {"node_type":"G","node_name":"g","node_port":11000},
            {"node_type":"D","node_name":"d","node_port":11009}]}}
        facts = {"running":4, "datanodes":[{"name":"d","port":11009}]}
        self.assertEqual(check_inventory(json.dumps(facts), evidence), facts)
        for wrong in (dict(facts,running=True), dict(facts,datanodes=[]),
                      dict(facts,datanodes=[{"name":"g","port":11000}]), dict(facts,comment="extra")):
            with self.assertRaises(ValueError):
                check_inventory(json.dumps(wrong), evidence)
        with self.assertRaises(KeyError):
            check_inventory(json.dumps(facts), {"status":evidence["status"]})

    def test_incident_distinguishes_stopped_from_unknown(self):
        control = {"ok": True, "state": "degraded", "details_available": True}
        catalog = {"ok": True}
        node = {"name": "dn02", "endpoint": "h:3", "state": "stopped", "sources": ["control", "catalog"]}
        evidence = {"inspect": {"sources": {"control": control, "catalog": catalog}, "nodes": [node]}}
        control["stopped"] = 1
        form = incident_schema(evidence["inspect"])["properties"]["stopped_names"]
        self.assertEqual((form["minItems"], form["maxItems"]), (1, 1))
        facts = {"state": "degraded", "stopped_names": ["dn02"]}
        self.assertEqual(check_incident(json.dumps(facts), evidence), facts)
        for wrong in (dict(facts, stopped_names=[]), dict(facts, stopped_names=["cn01"])):
            with self.assertRaises(ValueError):
                check_incident(json.dumps(wrong), evidence)
        self.assertTrue(stopped_evidence(evidence["inspect"])[0]["catalog_match"])
        catalog["ok"] = False
        self.assertIsNone(stopped_evidence(evidence["inspect"])[0]["catalog_match"])
        evidence["inspect"]["sources"]["control"] = {"ok": False}
        missing = {"state": None, "stopped_names": None}
        self.assertEqual(check_incident(json.dumps(missing), evidence), missing)
        self.assertIsNone(stopped_evidence(evidence["inspect"]))
        with self.assertRaises(ValueError):
            check_incident(json.dumps({"state": None, "stopped_names": []}), evidence)

    def test_placement_ties_empty_and_unmeasured_are_distinct(self):
        data = {"status": "counted", "total_rows": 2,
                "nodes": [{"node_id": -7, "rows": 1}, {"node_id": 1, "rows": 1}]}
        evidence = {"table-placement": data}
        form = placement_schema(data)["properties"]["largest_node_ids"]
        self.assertEqual((form["minItems"], form["maxItems"], form["items"]["enum"]), (2, 2, [-7, 1]))
        answer = {"status": "counted", "total_rows": 2, "largest_node_ids": [1, -7]}
        self.assertEqual(check_placement(json.dumps(answer), evidence), answer)
        for ids in ([1], [-7, True], [-7, -7]):
            with self.assertRaises(ValueError):
                check_placement(json.dumps(dict(answer, largest_node_ids=ids)), evidence)
        data.update(total_rows=0, nodes=[{"node_id": 1, "rows": 0}])
        empty = dict(answer, total_rows=0, largest_node_ids=[])
        self.assertEqual(check_placement(json.dumps(empty), evidence), empty)
        unsupported = dict(status="unsupported", total_rows=None, largest_node_ids=None)
        self.assertEqual(check_placement(json.dumps(unsupported), {"table-placement": {"status": "unsupported"}}), unsupported)
        with self.assertRaises(ValueError):
            check_placement(json.dumps(dict(unsupported, total_rows=0)), {"table-placement": {"status": "unsupported"}})

    def test_placement_work_order_counts_only_the_requested_relation(self):
        box = Sandbox()
        self.addCleanup(box.tmp.cleanup)
        target = dict(database="postgres", schema="public", table="events")
        self.assertEqual(box.call("table-create", **target, columns=["id:integer"], shard_key="id", apply=True)[0], 0)
        def tool_call(table):
            fn = {"name": "table-placement", "arguments": json.dumps(dict(database="postgres", table=table))}
            return {"tool_calls": [{"id": table, "type": "function", "function": fn}]}
        answer = {"status": "counted", "total_rows": 0, "largest_node_ids": []}
        messages = [tool_call("wrong"), tool_call("events"), {"content": json.dumps(answer)}]
        args = SimpleNamespace(question="统计 events", placement=target, fixture=True, model="test", base_url="")
        stream = io.StringIO()
        with patch("agent.completion", side_effect=messages), redirect_stdout(stream):
            asyncio.run(conversation(args, box.env))
        trace = [json.loads(line) for line in stream.getvalue().splitlines()]
        rejected, accepted = [r["payload"] for r in trace if r["event"] == "tool_result"]
        self.assertFalse(rejected["ok"])
        self.assertTrue(accepted["ok"])
        self.assertEqual(trace[-1]["verified_facts"], answer)
        self.assertEqual(len([c for c in box.calls() if c[-2:] == ["-f", "-"]]), 1)

    def test_access_work_order_rejects_default_schema_for_a_named_schema(self):
        box = Sandbox()
        self.addCleanup(box.tmp.cleanup)
        target = dict(database="postgres", schema="audit", table="ledger", role="reader", privilege="SELECT")
        def request(identifier, args):
            fn = {"name": "privilege-explain", "arguments": json.dumps(args)}
            return {"tool_calls": [{"id": identifier, "type": "function", "function": fn}]}
        answer = dict.fromkeys(("effective", "grant_option", "schema_usage", "acl_routes"))
        messages = [request("first", {k: v for k, v in target.items() if k != "schema"}),
                    request("second", target), {"content": json.dumps(answer)}]
        args = SimpleNamespace(access=target, placement=None, question="", fixture=True, model="test", base_url="")
        stream = io.StringIO()
        with patch("agent.completion", side_effect=messages) as model, redirect_stdout(stream):
            asyncio.run(conversation(args, box.env))
        function = model.call_args_list[0].args[3][0]["function"]
        self.assertIn("schema", function["parameters"]["required"])
        trace = [json.loads(line) for line in stream.getvalue().splitlines()]
        rejected, accepted = [row["payload"] for row in trace if row["event"] == "tool_result"]
        self.assertEqual(rejected["error"]["expected"], target)
        self.assertEqual(accepted["result"]["status"], "not_found")
        self.assertEqual(trace[-1]["verified_facts"], answer)
        self.assertEqual(len(box.calls()), 1)

    def test_lock_work_order_retries_wrong_database_and_checks_real_stdio_result(self):
        import lock_review
        box = Sandbox()
        self.addCleanup(box.tmp.cleanup)
        args = SimpleNamespace(question="查 postgres 的锁", placement=None, locks={"database": "postgres"},
                               fixture=True, model="test", base_url="")
        def request(db):
            fn = {"name": "lock-waits", "arguments": json.dumps({"database":db})}
            return {"tool_calls": [{"id":db, "type":"function", "function":fn}]}
        facts = {"waiter_count":0, "terminal_blocker_pids":[], "prepared_transaction_blocker":False}
        with patch("agent.completion", side_effect=[request("other"), request("postgres"),
                                                   {"content":json.dumps(facts)}]), redirect_stdout(io.StringIO()) as out:
            asyncio.run(conversation(args, box.env))
        logs = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual(len(box.calls()), 1)
        self.assertEqual(logs[-1]["verified_facts"], facts)
        self.assertFalse(next(r["payload"] for r in logs if r["event"] == "tool_result")["ok"])
        obs = {"lock-waits":{"waiter_count":200, "terminal_blocker_pids":None, "prepared_transaction_blocker":True, "waiters":[]}}
        self.assertEqual(lock_review.schema(obs)["properties"]["terminal_blocker_pids"], {"type":"null"})
        for wrong in (dict(waiter_count=200, terminal_blocker_pids=[], prepared_transaction_blocker=True),
                      dict(waiter_count=200, terminal_blocker_pids=None, prepared_transaction_blocker=1),
                      dict(waiter_count=False, terminal_blocker_pids=None, prepared_transaction_blocker=True)):
            with self.assertRaises(ValueError):
                lock_review.verify(json.dumps(wrong), obs)
