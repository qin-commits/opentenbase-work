"""Single-node maintenance and agreement between independent native sources."""
import json
import sys
import unittest

from harness import Sandbox


class NodeOperations(unittest.TestCase):
    def setUp(self):
        self.box = Sandbox()
        self.addCleanup(self.box.tmp.cleanup)

    def test_preview_and_selector_validation(self):
        code, reply = self.box.run("stop", "--node", "dn01")
        self.assertEqual(code, 0)
        plan = reply["result"]
        self.assertEqual((plan["scope"], plan["node"], plan["command"][-2:]), ("node", "dn01", ["-n", "dn01"]))
        self.assertEqual(self.box.call("stop")[1]["result"]["scope"], "whole-instance")
        for node in ("", None, "dn-master", ["dn01"], "dn01,dn02"):
            with self.subTest(node=node):
                self.assertEqual(self.box.call("stop", node=node, apply=True)[0], 2)
        self.assertEqual(self.box.calls(), [])

    def test_target_only_changes_once_and_sql_keeps_registration(self):
        code, baseline = self.box.call("inspect")
        self.assertEqual(code, 0)
        first = self.box.call("stop", node="dn01", apply=True)[1]["result"]
        self.assertEqual((first["scope"], first["mode"], first["native"]["success"]), ("node", "applied", 1))
        report = self.box.run("inspect")[1]["result"]
        dn, = [row for row in report["nodes"] if row["name"] == "dn01"]
        self.assertEqual((dn["type"], dn["state"], dn["sources"]), ("D", "stopped", ["control","catalog"]))
        self.assertEqual(report["sources"]["control"]["running"], 2)
        self.assertTrue(report["sources"]["catalog"]["ok"])
        self.assertEqual(self.box.call("stop", node="dn01", apply=True)[1]["result"]["mode"], "unchanged")
        self.assertEqual([call[-2:] for call in self.box.calls() if call[1] == "stop"], [["-n", "dn01"]])
        self.box.call("start", node="dn01", apply=True)
        self.assertEqual(self.box.call("inspect")[1], baseline)

    def test_unknown_or_ambiguous_name_never_runs_mutation(self):
        self.assertEqual(self.box.call("stop", node="dn02", apply=True)[1]["error"]["code"], "precondition")
        self.box.env["FIXTURE_STDOUT"] = (
            "Node dn01(h:1) is Running\nNode dn01(h:2) is Running\n"
            "[Result] Total: 2, Running: 2, Stopped: 0, Unknown: 0")
        self.assertEqual(self.box.call("stop", node="dn01", apply=True)[1]["error"]["code"], "precondition")
        self.box.env["FIXTURE_STDOUT"] = "[Result] Total: 1, Running: 1, Stopped: 0, Unknown: 0"
        self.assertEqual(self.box.call("stop", node="dn01", apply=True)[1]["error"]["code"], "precondition")
        self.assertTrue(all(call[1] == "status" for call in self.box.calls()))

    def test_native_failure_identifies_selection_or_mutation_phase(self):
        tool = self.box.path / "controller"
        tool.write_text("#!/bin/sh\nexit 1\n")
        tool.chmod(0o755)
        self.box.env["OTB_CTL"] = str(tool)
        error = self.box.call("start", node="dn01", apply=True)[1]["error"]
        self.assertEqual(error["details"], {"phase": "select", "scope": "node", "node": "dn01", "native_exit": 1})
        tool.write_text("#!/bin/sh\nif [ \"$1\" = status ]; then\n"
                        "echo 'Node dn01(h:2100) is Stopped'\n"
                        "echo '[Result] Total: 1, Running: 0, Stopped: 1, Unknown: 0'\nelse exit 1; fi\n")
        error = self.box.call("start", node="dn01", apply=True)[1]["error"]
        self.assertEqual(error["details"], {"phase": "apply", "scope": "node", "node": "dn01",
                                           "endpoint": "h:2100", "native_exit": 1})

    def test_single_node_acknowledgement_must_match_full_snapshot(self):
        tool = self.box.path / "controller"
        # A controller accepts one node but changes both nodes.
        changed = self.box.path / "changed"
        tool.write_text("#!" + sys.executable + "\nfrom pathlib import Path\nimport sys\n"
                        + f"changed = Path({str(changed)!r})\n"
                        + "if sys.argv[1] == 'stop':\n"
                          "    changed.touch()\n    print('[Result] Total: 1, Success: 1, Failed: 0')\n"
                          "else:\n    down = changed.exists()\n"
                          "    for i in (1, 2): print(f\"Node dn0{i}(h:{i}) is {'Stopped' if down else 'Running'}\")\n"
                          "    print(f'[Result] Total: 2, Running: {0 if down else 2}, Stopped: {2 if down else 0}, Unknown: 0')\n")
        tool.chmod(0o755)
        self.box.env["OTB_CTL"] = str(tool)
        code, reply = self.box.call("stop", node="dn01", apply=True)
        self.assertEqual((code, reply["error"]["code"]), (4, "postcondition"))
        self.assertEqual(reply["error"]["details"]["status"]["stopped"], 2)

    def test_inspect_when_one_or_both_sources_fail(self):
        self.box.call("stop", node="cn01", apply=True)
        report = self.box.run("inspect")[1]["result"]
        self.assertEqual(report["sources"]["catalog"]["error"]["details"]["sqlstate"], "08006")
        self.assertTrue(all(row["sources"] == ["control"] and row["type"] is None for row in report["nodes"]))
        self.box.call("start", node="cn01", apply=True)
        del self.box.env["OTB_CTL_CONFIG"]
        report = self.box.call("inspect")[1]["result"]
        self.assertTrue(all(row["sources"] == ["catalog"] and row["state"] is None for row in report["nodes"]))
        del self.box.env["PGHOST"]
        rc, reply = self.box.run("inspect")
        self.assertEqual((rc, reply["error"]["code"]), (4, "unavailable"))
        self.assertEqual(set(reply["error"]["details"]["sources"]), {"control","catalog"})

    def test_endpoint_disagreement_and_ambiguous_catalog_entries_stay_separate(self):
        fixture = self.box.path / "catalog"
        row = dict(node_name="dn01", node_type="D", node_host="elsewhere", node_port=11001)
        duplicate = dict(node_name="cn01", node_type="C", node_host="cn.fixture.invalid", node_port=11000)
        fixture.write_text("#!" + sys.executable + "\nprint(" + repr(json.dumps([row,duplicate,duplicate])) + ")\n")
        fixture.chmod(0o755)
        self.box.env["OTB_PSQL"] = str(fixture)
        report = self.box.call("inspect")[1]["result"]
        self.assertEqual(len(report["nodes"]), 6)
        for row in report["nodes"]:
            self.assertEqual(len(row["sources"]), 1)
            if row["sources"] == ["catalog"]:
                self.assertIsNone(row["state"])
