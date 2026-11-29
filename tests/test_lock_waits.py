"""Exercise the installed contract, sampling races and PID boundaries."""
import json
import unittest

from harness import Sandbox


class LockWaits(unittest.TestCase):
    def setUp(self):
        self.box = Sandbox()
        self.addCleanup(self.box.tmp.cleanup)

    @staticmethod
    def sample(pairs, local):
        rows = [{"pid": pid, "requests": [{"lock_type": "relation", "mode": "AccessExclusiveLock"}],
                 "blockers": blockers} for pid, blockers in pairs]
        return dict(database="postgres", node="cn01", sampled_at="2026-11-27T00:00:00.000000Z", waiters=rows, waiter_count=len(rows), local_blockers=local)

    def call(self, sample):
        self.box.env["FIXTURE_STDOUT"] = json.dumps(sample)
        return self.box.call("lock-waits", database="postgres")

    def test_empty_is_distinct_from_unavailable(self):
        code, reply = self.box.run("lock-waits", "--database", "postgres")
        self.assertEqual((code, reply["result"]["waiter_count"], reply["result"]["terminal_blocker_pids"]), (0, 0, []))
        code, reply = self.box.call("lock-waits", database="absent")
        self.assertEqual((code, reply["error"]["code"]), (4, "native"))

    def test_fan_in_chain_duplicate_parallel_pids_and_prepared_transaction(self):
        code, reply = self.call(self.sample([(20, [10, 10, 11]), (22, [20, 0, 99]), (21, [20])], [10, 11, 20]))
        self.assertEqual(code, 0)
        data = reply["result"]
        self.assertEqual([r["pid"] for r in data["waiters"]], [20, 21, 22])
        self.assertEqual(data["waiters"][0]["blocker_pids"], [10, 11])
        self.assertEqual(data["terminal_blocker_pids"], [10, 11])
        self.assertEqual(data["other_blocker_pids"], [99])
        self.assertTrue(data["prepared_transaction_blocker"])

    def test_transient_and_cyclic_observations(self):
        _, reply = self.call(self.sample([(14, [13]), (13, [14]), (15, [])], [13, 14]))
        data = reply["result"]
        self.assertEqual(data["terminal_blocker_pids"], [])
        self.assertEqual(data["waiter_count"], 3)
        self.assertEqual(data["waiters"][2]["blocker_pids"], [])

    def test_truncation_does_not_manufacture_a_terminal_pid(self):
        sample = self.sample([(p, [999]) for p in range(1, 129)], [999])
        sample["waiter_count"] = 129
        code, reply = self.call(sample)
        self.assertEqual(code, 0)
        self.assertIsNone(reply["result"]["terminal_blocker_pids"])
        self.assertTrue(reply["result"]["truncated"])

    def test_malformed_counts_and_pid_values(self):
        for delta in [dict(waiter_count=True), dict(waiter_count=2), dict(database="wrong"), dict(local_blockers=[777])]:
            rc, reply = self.call(dict(self.sample([(10, [20])], [20]), **delta))
            self.assertEqual((rc, reply["error"]["code"]), (4, "protocol"))
        for pairs in [[(10, [False])], [(0, [])], [(11, [-1])], [(22, []), (22, [])]]:
            rc, reply = self.call(self.sample(pairs, []))
            self.assertEqual((rc, reply["error"]["code"]), (4, "protocol"))
