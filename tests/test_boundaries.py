import random
import sys
import time
import unittest

from harness import Sandbox


class BoundaryCases(unittest.TestCase):
    def setUp(self):
        self.box = Sandbox()
        self.addCleanup(self.box.tmp.cleanup)

    def test_duplicate_keys_and_abbreviated_apply(self):
        for raw in ('{"operation":"status","operation":"stop","arguments":{"apply":true}}',
                    '{"operation":"stop","arguments":{"apply":false,"apply":true}}'):
            self.assertEqual(self.box.run("invoke", raw=raw)[0], 2)
        self.assertEqual(self.box.run("stop", "--a")[0], 2)
        self.assertEqual(self.box.calls(), [])

    def test_single_operation_schema_matches_invoke(self):
        _, all_ops = self.box.run("schema")
        _, grant = self.box.run("schema", "grant")
        entry = next(op for op in all_ops["oneOf"] if op["properties"]["operation"]["const"] == "grant")
        expected = entry["properties"]["arguments"]
        self.assertEqual({key: grant[key] for key in expected}, expected)
        self.assertEqual(grant["properties"]["role"]["not"], {"const":"public"})
        rc, res = self.box.call("grant", database="d", table="t", privileges=["SELECT"], role="r")
        self.assertEqual(rc, 2)
        self.assertEqual(res["error"]["details"], {"missing":["privilege"],"unknown":["privileges"]})

    def test_status_optional_native_detail(self):
        self.box.env["FIXTURE_STDOUT"] = (
            "Instance name: my_lab\nVersion: v5.21\n"
            "Node dn01(10.0.0.1:1234) is Stopped \nNode cn01(10.0.0.1) is Running \n"
            "[Result] Total: 2, Running: 1, Stopped: 1, Unknown: 0")
        result = self.box.call("status")[1]["result"]
        self.assertEqual((result["state"], result["instance"], result["version"]), ("degraded","my_lab","v5.21"))
        self.assertEqual(result["nodes"], [{"name":"cn01","endpoint":"10.0.0.1","state":"running"},
                                           {"name":"dn01","endpoint":"10.0.0.1:1234","state":"stopped"}])
        self.box.env["FIXTURE_STDOUT"] = self.box.env["FIXTURE_STDOUT"].replace("is Running", "is RuNode nning")
        result = self.box.call("status")[1]["result"]
        self.assertNotIn("nodes", result)
        self.assertEqual(result["state"], "degraded")

    def test_confirmation_observed_target_count(self):
        tool = self.box.path / "ctl-zero"
        tool.write_text('#!/bin/sh\nif [ "$1" = start ]; then\n'
                        'echo "[Result] Total: 0, Success: 0, Failed: 0"\nelse\n'
                        'echo "[Result] Total: 1, Running: 1, Stopped: 0, Unknown: 0"\nfi\n')
        tool.chmod(0o755)
        self.box.env["OTB_CTL"] = str(tool)
        rc, reply = self.box.call("start", apply=True)
        self.assertEqual((rc, reply["error"]["code"]), (4, "postcondition"))
        self.assertEqual(reply["error"]["details"]["native"]["total"], 0)
        self.assertEqual(reply["error"]["details"]["status"]["total"], 1)

    def test_accepted_mutation_unavailable_verification(self):
        self.box.env["FIXTURE_STDOUT"] = "[Result] Total: 1, Success: 1, Failed: 0"
        rc, reply = self.box.call("stop", apply=True)
        self.assertEqual(rc, 4)
        self.assertEqual(reply["error"]["details"], {"phase":"verify","native":{"total":1,"success":1,"failed":0}})
        self.assertEqual([r[1] for r in self.box.calls()], ["stop","status"])

    def test_bounds_for_native_counters(self):
        self.box.env["FIXTURE_STDOUT"] = "[Result] Total: " + "1"*4500 + ", Running: 1, Stopped: 0, Unknown: 0"
        self.assertEqual(self.box.call("status")[1]["error"]["code"], "protocol")

    def test_structured_database_error(self):
        rc, reply = self.box.call("db-create", database="postgres", apply=True)
        self.assertEqual(rc, 4)
        self.assertEqual(reply["error"]["details"], {"native_exit":1,"sqlstate":"42P04"})

    def test_zero_exit_with_privilege_warning(self):
        script = self.box.path / "psql-warning"
        self.box.env["OTB_PSQL"] = str(script)
        for action, code in [("grant", "01007"), ("revoke", "01006")]:
            diagnostic = f"({code})" if action == "grant" else f"{code}:"
            script.write_text(f'#!/bin/sh\necho "警告:  {diagnostic} privilege warning" >&2\n')
            script.chmod(0o755)
            rc, reply = self.box.call(action, database="d", table="t", role="r", privilege="SELECT", apply=True)
            self.assertEqual((rc, reply["error"]["code"]), (4, "privilege"))
            self.assertEqual(reply["error"]["details"], {"native_exit":0,"sqlstate":code})

    def test_grant_retains_role_and_observes_warning_despite_caller_filter(self):
        script = self.box.path / "psql-filter"
        script.write_text('#!/bin/sh\ncase "$PGOPTIONS" in\n'
                          '  *role=reader*"client_min_messages=error"*"client_min_messages=warning") '
                          'echo "WARNING:  (01007) not granted" >&2 ;;\nesac\n')
        script.chmod(0o755)
        self.box.env.update(OTB_PSQL=str(script), PGOPTIONS="-c role=reader -c client_min_messages=error")
        code, reply = self.box.call("grant", database="postgres", table="t", role="r", privilege="SELECT", apply=True)
        self.assertEqual(code, 4)
        self.assertEqual(reply["error"]["details"]["sqlstate"], "01007")

    def test_config_symlink_loop(self):
        p = self.box.path / "loop.ini"
        p.symlink_to(p)
        self.box.env["OTB_CTL_CONFIG"] = str(p)
        self.assertEqual(self.box.call("status")[1]["error"]["code"], "config")

    def test_log_reference_across_blocks(self):
        rng = random.Random(108)
        lines = [rng.choice(["甲乙","error","", "普通记录", "error: 错误"]) * rng.randint(0, 10)
                 for _ in range(45000)]
        log = ("\r\n".join(lines) + "\n" + "a"*68000 + "🚀\nlast error").encode()
        (self.box.path / "node.log").write_bytes(log)
        floor = max(0, len(log)-1024*1024)
        reference = log[floor:]
        if floor and log[floor-1:floor] != b"\n":
            reference = reference.partition(b"\n")[2]
        for keyword, limit in [("", 1), ("", 200), ("🚀", 10), ("甲", 163), ("missing", 200)]:
            with self.subTest(keyword=keyword, limit=limit):
                expected = [s for s in reference.decode().splitlines() if keyword in s][-limit:]
                self.assertEqual(self.box.call("logs", contains=keyword, lines=limit)[1]["result"],
                                 {"lines":expected,"window_truncated":bool(floor)})

    def test_timeout_stops_local_descendant(self):
        marker = self.box.path / "late-effect"
        child = "import time;from pathlib import Path;time.sleep(1.8);Path(" + repr(str(marker)) + ").touch()"
        tool = self.box.path / "ctl-helper"
        tool.write_text("#!" + sys.executable + "\nimport subprocess,sys\n"
                        "subprocess.Popen([sys.executable, '-c', " + repr(child) + "])\n")
        tool.chmod(0o755)
        self.box.env.update(OTB_CTL=str(tool), OTB_TIMEOUT="1")
        rc, res = self.box.call("status")
        self.assertEqual((rc, res["error"]["code"]), (4, "timeout"))
        time.sleep(1.1)
        self.assertFalse(marker.exists())
