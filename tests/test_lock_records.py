"""Replay the shipped OpenTenBase lock-queue evidence without a database or SDK."""
import copy
import json
import sys
import unittest

from harness import ROOT

sys.path.insert(0, str(ROOT / "demo"))
from build_locks import RECORD, build, stages


class LockRecords(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.trace = [json.loads(line) for line in RECORD.read_text(encoding="utf-8").splitlines()]

    def test_releases_reads_and_independent_observations(self):
        clients, samples = stages(self.trace)
        by_stage = {r["stage"]: i for i, r in samples}
        def received(name, value):
            i, = [i for i, r in enumerate(self.trace, 1) if i <= by_stage["finished"] and r["event"] == "session_output"
                  and r["session"] == name and r["output"] == value]
            return i
        self.assertLess(received("holder", "7"), by_stage["held"])
        self.assertLess(by_stage["queue"], received("holder", "released"))
        self.assertLess(received("maintenance", "acquired"), by_stage["handoff"])
        self.assertLess(by_stage["handoff"], received("maintenance", "released"))
        self.assertLess(received("maintenance", "released"), received("reader", "7"))
        self.assertLess(received("reader", "7"), by_stage["reader_resumed"])
        self.assertLess(received("reader", "released"), by_stage["finished"])
        times = [r["result"]["sampled_at"] for _,r in samples]
        self.assertEqual(times, sorted(set(times)))
        for _, row in samples:
            self.assertIn("pg_catalog.pg_locks", row["native_query"])
            self.assertIn("public.queue_demo", row["native_query"])
        control, = [r["response"]["result"] for r in self.trace if r["event"] == "cluster_status"]
        self.assertEqual((control["running"], control["total"]), (4, 4))
        other, = [r["result"] for r in self.trace if r["event"] == "other_database"]
        self.assertEqual(other["database"], "postgres")
        self.assertTrue(set(clients.values()).isdisjoint(w["pid"] for w in other["waiters"]))

    def test_restricted_observer_and_cleanup(self):
        auditor = self.trace[0]["auditor"]
        db = self.trace[0]["database"]
        sql = [r for r in self.trace if r["event"] == "sql"]
        self.assertTrue(any(r["statement"] == "SELECT current_user" and r["output"] == auditor and
                            r["role"] == auditor and r["database"] == db for r in sql))
        self.assertTrue(any(r["role"] == auditor and r["database"] == db and r["exit"] != 0 and
                            r["statement"] == "SELECT id FROM public.queue_demo" and r["sqlstate"] == "42501" for r in sql))
        self.assertTrue(any(r["statement"] == f'DROP DATABASE "{db}"' and r["exit"] == 0 for r in sql))
        self.assertTrue(any(r["statement"] == f'DROP ROLE "{auditor}"' and r["exit"] == 0 for r in sql))

    def test_prepared_transaction_rollback_restores_reader_and_discards_insert(self):
        held, = [i for i, row in enumerate(self.trace) if row["event"] == "prepared_wait"]
        snapshot = self.trace[held]
        gid = snapshot["gid"]
        self.assertIn(gid, [row.get("output") for row in self.trace[:held] if row["event"] == "sql"])
        released, = [i for i, row in enumerate(self.trace) if row["event"] == "prepared_released"]
        interval = self.trace[held + 1:released]
        rollback, = [i for i, row in enumerate(interval) if row.get("statement") == f"ROLLBACK PREPARED '{gid}'" and row["exit"] == 0]
        reads = interval[rollback + 1:]
        self.assertTrue(any(row.get("session") == "reader" and row.get("output") == "7" for row in reads))
        self.assertTrue(any(row.get("statement") == "SELECT id FROM public.queue_demo ORDER BY id"
                            and row["output"] == "7" for row in reads))
        self.assertTrue(any("pg_prepared_xacts" in row.get("statement", "") and row.get("output") == "" for row in reads))

    def test_model_answers_and_reproducible_page(self):
        self.assertEqual(len([r for r in self.trace if r["event"] == "answer"]), 2)
        self.assertEqual((ROOT / "demo/锁等待.html").read_text(encoding="utf-8"), build(self.trace))

    def test_wrong_direction_grant_state_or_model_pid_are_rejected(self):
        for change in ("edge", "mode", "answer"):
            with self.subTest(change=change):
                trace = copy.deepcopy(self.trace)
                q = next(r for r in trace if r.get("stage") == "queue")
                if change == "edge":
                    q["result"]["waiters"][0]["blocker_pids"] = []
                elif change == "mode":
                    row = next(x for x in q["native_rows"] if not x["granted"])
                    row["granted"] = True
                else:
                    answer = next(r for r in trace if r["event"] == "answer")
                    answer["model_text"] = '{"waiter_count":2,"terminal_blocker_pids":[0]}'
                with self.assertRaises(ValueError):
                    build(trace)
