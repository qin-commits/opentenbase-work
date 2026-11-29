import json
import subprocess
import sys
import unittest

from harness import ROOT, Sandbox


class CLIContract(unittest.TestCase):
    def setUp(self):
        self.box = Sandbox()
        self.addCleanup(self.box.tmp.cleanup)

    def test_schema_and_required_fields(self):
        code, schema = self.box.run("schema")
        choices = {c["properties"]["operation"]["const"]: c["properties"]["arguments"]
                   for c in schema["oneOf"]}
        self.assertEqual(code, 0)
        self.assertEqual(len(choices), 19)
        self.assertEqual(set(choices["table-create"]["required"]), {"database", "table", "columns"})
        self.assertNotIn("apply", choices["status"]["properties"])
        self.assertFalse(choices["grant"]["properties"]["apply"]["default"])

    def test_nodes_and_status_are_distinct(self):
        _, result = self.box.call("nodes")
        self.assertEqual([r["node_type"] for r in result["result"]["nodes"]], ["C", "D"])
        code, result = self.box.run("status")
        self.assertEqual((code, result["result"]["running"]), (0, 3))

    def test_preview_routes_database_and_builds_distributed_ddl(self):
        args = ["table-create", "--database", "course", "--table", "event", "--column", "id:bigint",
                "--column", "note:text", "--shard-key", "id"]
        code, res = self.box.run(*args)
        self.assertEqual(code, 0)
        self.assertEqual(res["result"], {"mode": "preview", "database": "course",
            "sql": 'CREATE TABLE "public"."event" ("id" bigint, "note" text) DISTRIBUTE BY SHARD ("id")'})
        self.assertEqual(self.box.calls(), [])

    def test_all_changes_preview_without_native_calls(self):
        table = dict(database="course", table="events")
        acl = dict(table, role="reader", privilege="SELECT")
        jobs = {"db-create": {"database": "course"}, "table-create": dict(table, columns=["id:integer"]),
                "role-create": {"role": "reader"}, "grant": acl, "revoke": acl, "start": {}, "stop": {}}
        for name, args in jobs.items():
            with self.subTest(name=name):
                code, res = self.box.call(name, **args)
                self.assertEqual((code, res["result"]["mode"]), (0, "preview"))
        self.assertEqual(self.box.calls(), [])

    def test_sql_and_permission_roundtrip(self):
        def call(name, **args):
            code, res = self.box.call(name, **args)
            self.assertEqual(code, 0, res)
            return res["result"]
        call("db-create", database="course", apply=True)
        call("role-create", role="reader", apply=True)
        table = dict(database="course", table="events")
        call("table-create", **table, columns=["id:bigint", "note:text"], shard_key="id", apply=True)
        acl = dict(table, role="reader", privilege="SELECT")
        for action, expected in [("grant", True), ("revoke", False)]:
            call(action, **acl, apply=True)
            self.assertEqual(call("privilege-check", **acl)["effective"], expected)
        sql_calls = self.box.calls()
        self.assertEqual([c[-3] for c in sql_calls], ["postgres", "postgres"] + ["course"] * 5)
        self.assertEqual(sql_calls[3][-1], 'GRANT SELECT ON TABLE "public"."events" TO "reader"')
        self.assertEqual(sql_calls[5][-1], 'REVOKE SELECT ON TABLE "public"."events" FROM "reader"')

    def test_existing_database_error_remains_visible(self):
        code, res = self.box.call("db-create", database="postgres", apply=True)
        self.assertEqual((code, res["error"]["code"]), (4, "native"))
        self.assertIn("42P04", res["error"]["message"])

    def test_lifecycle_observes_status_after_each_mutation(self):
        for action, expected in [("stop", "stopped"), ("start", "running")]:
            code, res = self.box.call(action, apply=True)
            self.assertEqual((code, res["result"]["status"]["state"]), (0, expected))
        self.assertEqual([c[1] for c in self.box.calls()], ["stop", "status", "start", "status"])

    def test_malformed_requests_and_types(self):
        for raw in ["[", "[]", '{"operation":[],"arguments":{}}', "{}",
                    '{"operation":"status","arguments":null}', " " * 65537]:
            with self.subTest(raw=raw[:30]):
                code, res = self.box.run("invoke", raw=raw)
                self.assertEqual((code, res["error"]["code"]), (2, "input"))
        for op, args in [("status", {"apply": True}), ("grant", {}), ("logs", {"lines": True}),
                         ("logs", {"lines": 0}), ("logs", {"lines": 201}), ("stop", {"apply": "true"}),
                         ("db-create", {"database": "x-y"}), ("role-create", {"role": "public"})]:
            with self.subTest(op=op, args=args):
                self.assertEqual(self.box.call(op, **args)[0], 2)
        self.assertEqual(self.box.run("not-a-command")[1]["error"]["code"], "input")
        self.assertEqual(self.box.calls(), [])

    def test_column_and_privilege_validation(self):
        for opts in [dict(columns=[]), dict(columns=["id:text", "id:date"]),
                     dict(columns=["id:numeric"]), dict(columns=["id:bigint"], shard_key="absent")]:
            self.assertEqual(self.box.call("table-create", database="d", table="t", **opts)[0], 2)
        self.assertEqual(self.box.call("grant", database="d", table="t", role="r", privilege="ALL")[0], 2)
        self.assertEqual(self.box.calls(), [])

    def test_logs_tail_filter_and_bounded_window(self):
        p = self.box.path / "node.log"
        p.write_bytes(b"old marker\n" + b"x" * (1024 * 1024) + b" marker\nalpha [ok]\nbeta [ok]\nend\n")
        _, res = self.box.call("logs", contains="[ok]", lines=1)
        self.assertEqual(res["result"], {"lines": ["beta [ok]"], "window_truncated": True})
        self.assertEqual(self.box.call("logs", contains="marker")[1]["result"]["lines"], [])
        self.assertEqual(self.box.calls(), [])

    def test_unknown_degraded_and_inconsistent_native_counters(self):
        for summary, expected in [("3, Running: 2, Stopped: 1, Unknown: 0", "degraded"),
                                  ("0, Running: 0, Stopped: 0, Unknown: 0", "unknown"),
                                  ("2, Running: 0, Stopped: 0, Unknown: 2", "unknown")]:
            self.box.env["FIXTURE_STDOUT"] = "[Result] Total: " + summary
            self.assertEqual(self.box.call("status")[1]["result"]["state"], expected)
        for output in ("unrecognized", "[Result] Total: 1, Running: 2, Stopped: 0, Unknown: 0"):
            self.box.env["FIXTURE_STDOUT"] = output
            self.assertEqual(self.box.call("status")[1]["error"]["code"], "protocol")

    def test_partial_success_with_zero_exit(self):
        self.box.env["FIXTURE_STDOUT"] = "[Result] Total: 3, Success: 2, Failed: 1"
        code, res = self.box.call("start", apply=True)
        self.assertEqual((code, res["error"]["code"]), (4, "partial"))

    def test_lifecycle_rejects_unmet_postcondition(self):
        # Simulate successful acknowledgements with one node still stopped.
        program = self.box.path / "ctl"
        program.write_text('#!/bin/sh\nif [ "$1" = status ]; then\n'
                           'echo "[Result] Total: 3, Running: 2, Stopped: 1, Unknown: 0"\nelse\n'
                           'echo "[Result] Total: 3, Success: 3, Failed: 0"\nfi\n')
        program.chmod(0o755)
        self.box.env["OTB_CTL"] = str(program)
        self.assertEqual(self.box.call("start", apply=True)[1]["error"]["code"], "postcondition")

    def test_bad_sql_output(self):
        self.box.env["FIXTURE_STDOUT"] = '{"x":1}'
        self.assertEqual(self.box.call("nodes")[1]["error"]["code"], "protocol")
        self.assertEqual(self.box.call("privilege-check", database="d", table="t", role="r",
                                       privilege="SELECT")[1]["error"]["code"], "protocol")

    def test_configuration_and_timeout(self):
        del self.box.env["PGHOST"]
        self.assertEqual(self.box.call("nodes")[0], 3)
        self.box.env["OTB_CTL"] = str(self.box.path / "missing")
        self.assertEqual(self.box.call("status")[0], 3)
        self.box.env["OTB_LOG_FILE"] = str(self.box.path / "missing.log")
        self.assertEqual(self.box.call("logs")[0], 3)
        sleeper = self.box.path / "slow"
        sleeper.write_text("#!" + sys.executable + "\nimport time\ntime.sleep(10)\n")
        sleeper.chmod(0o755)
        self.box.env.update(OTB_CTL=str(sleeper), OTB_TIMEOUT="1")
        self.assertEqual(self.box.call("status")[1]["error"]["code"], "timeout")

    def test_live_acceptance_driver_with_fixture_and_cleanup(self):
        proc = subprocess.run([sys.executable, str(ROOT / "tests/live_acceptance.py"), "--ddl", "--cycle", "--acl-warning"],
                              env=self.box.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        state = json.loads((self.box.path / "state.json").read_text())
        self.assertEqual(state["databases"], {"postgres": []})
        self.assertEqual(state["roles"], [])
        self.assertEqual(state["acl"], [])
        self.assertTrue(state["online"])
        self.assertEqual(state["probe_rows"], {})

    def test_installed_command_and_skill_entry(self):
        bindir, skilldir = self.box.path / "local bin", self.box.path / "skills"
        env = dict(self.box.env, OTB_BIN_DIR=str(bindir), OTB_SKILLS_DIR=str(skilldir))
        subprocess.run([str(ROOT / "install.sh")], env=env, check=True, capture_output=True)
        self.assertTrue((skilldir / "opentenbase-ops/SKILL.md").is_file())
        proc = subprocess.run([str(bindir / "otbctl"), "status"], env=env, check=True,
                              capture_output=True, text=True)
        self.assertEqual(json.loads(proc.stdout)["result"]["state"], "running")
        self.assertEqual(subprocess.run([str(ROOT / "install.sh")], env=env, capture_output=True).returncode, 1)


if __name__ == "__main__":
    unittest.main()
