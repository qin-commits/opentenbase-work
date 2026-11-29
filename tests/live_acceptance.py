"""Run on an explicitly selected OpenTenBase 5.x lab management host."""
import argparse
import json
import os
import subprocess
import sys
import unittest
import uuid
from pathlib import Path

BUNDLED_CLI = Path(__file__).resolve().parents[1] / "skills/opentenbase-ops/scripts/otbctl"
CLI = os.environ.get("OTB_LIVE_CLI", str(BUNDLED_CLI))


class LiveAcceptance(unittest.TestCase):
    def invoke(self, name, *, expected_error=None, env=None, **arguments):
        request = dict(operation=name, arguments=arguments)
        p = subprocess.run([CLI, "invoke"], input=json.dumps(request),
                           text=True, capture_output=True, env=env)
        reply = json.loads(p.stdout)
        print(json.dumps({"request": request, "exit": p.returncode, "response": reply},
                         ensure_ascii=False), flush=True)
        if expected_error:
            self.assertEqual(p.returncode, 4, reply)
            self.assertEqual(reply["error"]["code"], expected_error)
            return reply["error"]
        self.assertEqual(p.returncode, 0, reply)
        return reply["result"]

    def test_read_cluster(self):
        status = self.invoke("status")
        self.assertEqual(status["state"], "running")
        nodes = self.invoke("nodes")["nodes"]
        self.assertTrue({"C", "D"}.issubset({node["node_type"] for node in nodes}))
        if os.environ.get("OTB_LOG_FILE"):
            self.assertIsInstance(self.invoke("logs", lines=2)["lines"], list)

    def sql(self, database, sql, record=True, env=None):
        cmd = [os.environ.get("OTB_PSQL", "psql"), "-X", "-w", "-qAt", "-v", "ON_ERROR_STOP=1",
               "-v", "VERBOSITY=verbose", "-h", os.environ["PGHOST"], "-p", os.environ["PGPORT"],
               "-U", os.environ["PGUSER"], "-d", database, "-c", sql]
        proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, check=True, text=True, env=env,
                              stdout=subprocess.PIPE, timeout=int(os.environ.get("OTB_TIMEOUT", "60")))
        answer = proc.stdout.strip()
        if record:
            print(json.dumps({"database": database, "sql": sql, "stdout": answer}, ensure_ascii=False), flush=True)
        return answer

    def read_placement(self, db):
        query = "SELECT xc_node_id, message FROM public.events WHERE id = {}"
        placement = {}
        for key in range(1, 17):
            row = self.sql(db, query.format(key), record=False)
            node, separator, message = row.partition("|")
            self.assertEqual((separator, message), ("|", "course_probe"), row)
            placement.setdefault(int(node), []).append(key)
        print(json.dumps({"database": db, "query_template": query, "keys_by_node_id": placement}),
              flush=True)
        grouped = self.sql(db, "SELECT xc_node_id, count(*) FROM public.events GROUP BY xc_node_id ORDER BY xc_node_id")
        counts = {int(node): int(count) for node, count in (line.split("|") for line in grouped.splitlines())}
        self.assertEqual(counts, {node: len(keys) for node, keys in placement.items()})
        evidence = self.invoke("table-placement", database=db, table="events")
        self.assertEqual(evidence["status"], "counted")
        self.assertEqual(evidence["total_rows"], sum(counts.values()))
        self.assertFalse(evidence["unmapped_node_ids"])
        self.assertEqual({n["node_id"]: n["rows"] for n in evidence["nodes"] if n["rows"]}, counts)
        return placement

    def cleanup_database(self, db):
        # Distributed queries may retain idle pooled sessions on a DN.
        self.sql("postgres", f'CLEAN CONNECTION TO ALL FOR DATABASE "{db}"')
        self.sql("postgres", f'DROP DATABASE "{db}"')

    def cycle_cluster(self):
        # Check both configured data sources before interrupting a real cluster.
        inventory = self.invoke("inspect")
        registered = [r for r in inventory["nodes"] if r["type"] in ("C", "D")]
        self.assertEqual(inventory["sources"]["control"].get("state"), "running")
        self.assertTrue({"C", "D"}.issubset({r["type"] for r in registered}))
        self.assertTrue(all(r["sources"] == ["control", "catalog"] and r["state"] == "running"
                            for r in registered), "核对控制配置与 SQL 目录中的 CN/DN 端点后再启停")
        try:
            self.invoke("stop", apply=True)
            self.invoke("nodes", expected_error="native")
            down = self.invoke("inspect")["sources"]
            self.assertEqual(down["control"]["state"], "stopped")
            self.assertFalse(down["catalog"]["ok"])
        finally:
            state = self.invoke("status")["state"]
            if state in ("stopped", "degraded"):
                self.invoke("start", apply=True)
            elif state != "running":
                self.fail("集群状态未知，请核实实例状态后恢复")

    def test_distributed_ddl_and_permissions(self):
        token = uuid.uuid4().hex[:16]
        db, role = "otb_course_" + token, "otb_reader_" + token
        # LIFO cleanup removes the database containing the table before the role.
        self.invoke("role-create", role=role, apply=True)
        self.addCleanup(self.sql, "postgres", f'DROP ROLE "{role}"')
        if self.acl_warning:
            recipient = "otb_recipient_" + token
            self.invoke("role-create", role=recipient, apply=True)
            self.addCleanup(self.sql, "postgres", f'DROP ROLE "{recipient}"')
        self.invoke("db-create", database=db, apply=True)
        self.addCleanup(self.cleanup_database, db)
        duplicate = self.invoke("db-create", database=db, apply=True, expected_error="native")
        self.assertEqual(duplicate["details"]["sqlstate"], "42P04")
        table = dict(database=db, table="events")
        ddl = dict(table, columns=["id:bigint", "message:text"], shard_key="id")
        self.assertFalse(self.invoke("table-info", **table)["exists"])
        self.assertEqual(self.invoke("table-create", **ddl)["mode"], "preview")
        self.invoke("table-create", **ddl, apply=True)
        info = self.invoke("table-info", **table)
        self.assertEqual(info["distribution"], {"code": "S", "keys": ["id"]})
        self.assertEqual([(c["name"], c["type"]) for c in info["columns"]], [("id","bigint"), ("message","text")])
        empty = self.invoke("table-placement", **table)
        self.assertEqual((empty["status"], empty["total_rows"]), ("counted", 0))
        self.assertGreater(empty["catalog_members"], 0)
        self.assertTrue(all(n["rows"] == 0 and n["share_pct"] is None for n in empty["nodes"]))
        acl = dict(table, role=role, privilege="SELECT")
        self.invoke("grant", **acl, apply=True)
        self.assertTrue(self.invoke("privilege-check", **acl)["effective"])
        if self.acl_warning:
            env = os.environ.copy()
            env["PGOPTIONS"] = (env.get("PGOPTIONS", "") + " -c role=" + role).strip()
            self.assertEqual(self.sql(db, "SELECT current_user", env=env), role)
            allowed = self.invoke("table-placement", env=env, **table)
            self.assertEqual((allowed["status"], allowed["total_rows"]), ("counted", 0))
            recipient_acl = dict(acl, role=recipient)
            # Deliberately suppress client warnings in the caller's session settings.
            # The ACL command must still observe a refused grant.
            env["PGOPTIONS"] += " -c client_min_messages=error"
            denial = self.invoke("grant", **recipient_acl, apply=True, env=env, expected_error="privilege")
            self.assertEqual(denial["details"], {"native_exit": 0, "sqlstate": "01007"})
            self.assertFalse(self.invoke("privilege-check", **recipient_acl)["effective"])
        locator = self.sql(db, "SELECT pclocatortype FROM pg_catalog.pgxc_class "
                           "WHERE pcrelid = 'public.events'::regclass")
        self.assertEqual(locator, "S")
        rows = ", ".join(f"({key}, 'course_probe')" for key in range(1, 17))
        self.sql(db, "INSERT INTO public.events VALUES " + rows)
        before = self.read_placement(db)
        if self.cycle:
            self.cycle_cluster()
            self.assertEqual(self.read_placement(db), before)
        self.assertTrue(self.invoke("privilege-check", **acl)["effective"])
        self.invoke("revoke", **acl, apply=True)
        self.assertFalse(self.invoke("privilege-check", **acl)["effective"])
        if self.acl_warning:
            forbidden = self.invoke("table-placement", env=env, expected_error="native", **table)
            self.assertEqual(forbidden["details"]["sqlstate"], "42501")



if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="验收已运行的 OpenTenBase 5.x 分布式练习实例")
    parser.add_argument("--ddl", action="store_true", help="同时创建并清理本次测试产生的库、表和角色")
    parser.add_argument("--cycle", action="store_true", help="启停整个练习实例，恢复后复核数据与权限，配合 --ddl 使用")
    parser.add_argument("--acl-warning", action="store_true", help="验证缺少转授权能力时的返回值；需能 SET ROLE 到新角色")
    args = parser.parse_args()
    if (args.cycle or args.acl_warning) and not args.ddl:
        parser.error("--cycle 和 --acl-warning 需要 --ddl 创建隔离的测试对象")
    LiveAcceptance.cycle = args.cycle
    LiveAcceptance.acl_warning = args.acl_warning
    suite = unittest.TestSuite([LiveAcceptance("test_read_cluster")])
    if args.ddl:
        suite.addTest(LiveAcceptance("test_distributed_ddl_and_permissions"))
    result = unittest.TextTestRunner(verbosity=2, failfast=True).run(suite)
    sys.exit(not result.wasSuccessful())
