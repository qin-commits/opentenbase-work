"""Compare archived V5.21 inspections and exercise the public file/JSON contracts."""
import json
import sys
import unittest
from copy import deepcopy

from harness import ROOT, Sandbox

sys.path.insert(0, str(ROOT / "demo"))
from build_walkthrough import build, read_data
from snapshot_diff import compare


class InspectionComparison(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.captures, cls.events = read_data()

    def report(self, phase="node-before"):
        return deepcopy(self.captures[phase][0]["result"])

    def test_real_maintenance_stops_one_dn_and_restores_the_baseline(self):
        before, stopped, restored = [self.report("node-" + phase) for phase in ("before", "stopped", "restored")]
        for a, b, old, new in [(before, stopped, "running", "stopped"), (stopped, restored, "stopped", "running")]:
            result = compare(a, b)
            self.assertEqual(result["verdict"], "changed")
            self.assertTrue(all(source["comparable"] for source in result["coverage"].values()))
            self.assertEqual(result["changes"], [dict(source="control", kind="state_changed", name="dn0002",
                                                      endpoint="127.0.0.1:11009", before=old, after=new)])
        recovered = compare(before, restored)
        self.assertEqual((recovered["verdict"], recovered["changes"]), ("unchanged", []))

    def test_real_instance_stop_and_unavailable_catalog(self):
        down = self.report("cluster-stopped")
        result = compare(self.report("cluster-before"), down)
        self.assertEqual(result["coverage"]["catalog"], dict(before="available", after="unavailable", comparable=False))
        self.assertEqual(result["verdict"], "changed")
        self.assertEqual([(row["source"], row["after"]) for row in result["changes"]], [("control", "stopped")] * 4)
        partial = compare(down, down)
        self.assertEqual((partial["verdict"], partial["changes"]), ("inconclusive", []))

    def test_summary_only_counts_and_missing_control_endpoint_evidence(self):
        summary = self.report()
        summary["sources"]["control"]["details_available"] = False
        for row in summary["nodes"]:
            row.update(sources=["catalog"], state=None)
        down = self.report("node-stopped")
        result = compare(summary, down)
        self.assertEqual(result["coverage"]["control"]["before"], "summary_only")
        self.assertEqual(result["control_summary"]["after"]["stopped"], 1)
        self.assertEqual((result["verdict"], result["changes"]), ("changed", []))
        self.assertEqual(compare(summary, self.report())["verdict"], "inconclusive")
        summary["sources"]["control"] = {"ok": False}
        catalog_only = compare(summary, down)
        self.assertIsNone(catalog_only["instance"]["before"])
        self.assertIsNone(catalog_only["control_summary"]["before"])
        self.assertEqual(catalog_only["verdict"], "inconclusive")

    def test_relocated_endpoint_is_reported_separately_in_each_source(self):
        before, after = self.report(), self.report()
        after["nodes"][0]["endpoint"] = "127.0.0.1:12003"
        changes = compare(before, after)["changes"]
        self.assertEqual([(c["source"], c["kind"], c["endpoint"]) for c in changes],
                         [(plane, kind, "127.0.0.1:" + port) for plane in ("control", "catalog")
                          for kind, port in (("removed", "11003"), ("added", "12003"))])
        after["nodes"][0].update(state=None, sources=["catalog"])
        after["nodes"].append(dict(before["nodes"][0], type=None, sources=["control"]))
        catalog = compare(before, after)["changes"]
        self.assertEqual([c["source"] for c in catalog], ["catalog", "catalog"])

    def test_duplicate_catalog_rows_preserve_counts_and_ignore_order(self):
        after = self.report()
        node = after["nodes"][0]
        node.update(type=None, sources=["control"])
        for code in ("D", "C", "D"):
            after["nodes"].append(dict(node, type=code, state=None, sources=["catalog"]))
        after["sources"]["catalog"]["count"] += 2
        result = compare(self.report(), after)
        change, = result["changes"]
        self.assertEqual((change["kind"], change["before"], change["after"]),
                         ("registration_changed", ["C"], ["C", "D", "D"]))
        reordered = dict(after, nodes=list(reversed(after["nodes"])))
        self.assertEqual(compare(after, reordered)["verdict"], "unchanged")

    def test_inconsistent_or_unrelated_observations_are_rejected(self):
        for path, value in [
            (("sources", "control", "instance"), "unrelated"),
            (("sources", "control", "running"), True), (("sources", "control", "total"), 7),
            (("sources", "control", "state"), "unknown"), (("sources", "catalog", "count"), 0),
            (("nodes", 0, "sources"), [["control"]]), (("nodes", 0, "sources"), ["control", "control"]),
            (("nodes", 0, "state"), "stopped"), (("nodes", 0, "endpoint"), ""),
            (("sources", "control", "ok"), False), (("sources", "catalog", "ok"), "true"),
        ]:
            with self.subTest(path=path, value=value):
                changed = self.report()
                target = changed
                for key in path[:-1]:
                    target = target[key]
                target[path[-1]] = value
                with self.assertRaises(ValueError):
                    compare(self.report(), changed)
        with self.assertRaises(ValueError):
            compare(self.report(), {"nodes": [], "sources": {p: {"ok": False} for p in ("control", "catalog")}})

    def test_review_page_rebuilds_exactly_from_the_submitted_records(self):
        current = (ROOT / "demo/单节点维护.html").read_text(encoding="utf-8")
        self.assertEqual(build(self.captures, self.events), current)

    def test_archived_mcp_comparisons_match_the_cited_source_lines(self):
        records = ROOT / "demo/records"
        session, *calls = map(json.loads, (records / "comparison.jsonl").read_text(encoding="utf-8").splitlines())
        self.assertEqual(session["environment"], "offline-archived-inspections")
        self.assertIn("compare", session["tools"])
        self.assertEqual(len(calls), 4)
        for call in calls:
            inputs = []
            for ref in (call["before"], call["after"]):
                line = (records / ref["file"]).read_text(encoding="utf-8").splitlines()[ref["line"] - 1]
                response = json.loads(line[line.index("{"):])["response"]
                self.assertEqual((response["operation"], response["ok"]), ("inspect", True))
                inputs.append(response["result"])
            self.assertEqual(call["response"], {"ok": True, "operation": "compare", "result": compare(*inputs)})


class ComparisonInterfaces(unittest.TestCase):
    def setUp(self):
        self.box = Sandbox()
        self.addCleanup(self.box.tmp.cleanup)
        self.replies = read_data()[0]
        self.before = self.box.path / "before.json"
        self.after = self.box.path / "after.json"
        self.baseline = self.replies["node-before"][0]
        self.down = self.replies["node-stopped"][0]["result"]
        self.before.write_text(json.dumps(self.baseline))
        self.after.write_text(json.dumps(self.down))

    def test_local_files_and_inline_json_agree_without_native_commands(self):
        direct = self.box.run("compare", "--before", str(self.before), "--after", str(self.after))
        self.assertEqual(direct, self.box.call("compare", before=self.baseline["result"], after=self.down))
        self.assertEqual(direct[0], 0)
        self.assertEqual(direct[1]["result"]["changes"][0]["name"], "dn0002")
        self.assertEqual(self.box.calls(), [])

    def test_file_errors_and_inline_argument_errors(self):
        for blob in [b'{"a":0,"a":0}', b'\xff', b'{"operation":"inspect","ok":false}', b'{"operation":"status","ok":true}']:
            self.before.write_bytes(blob)
            code, reply = self.box.run("compare", "--before", str(self.before), "--after", str(self.after))
            self.assertEqual((code, reply["error"]["code"]), (2, "input"))
        self.before.unlink()
        code, reply = self.box.run("compare", "--before", str(self.before), "--after", str(self.after))
        self.assertEqual((code, reply["error"]["code"]), (3, "config"))
        for extra in [dict(before=str(self.after)), dict(before=self.baseline), dict(before=self.down, apply=True)]:
            code, reply = self.box.call("compare", after=self.down, **extra)
            self.assertEqual((code, reply["error"]["code"]), (2, "input"))
        self.assertEqual(self.box.calls(), [])
