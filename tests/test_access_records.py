"""Verify the submitted V5.21 observations and reproduce the offline report."""
import copy
import json
import sys
import unittest

from harness import ROOT

sys.path.insert(0, str(ROOT / "demo"))
from build_access import RECORD, build, reconcile


class AccessRecords(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.trace = [json.loads(line) for line in RECORD.read_text(encoding="utf-8").splitlines()]
        cls.rows = {stage: report for stage, _, report, _, _ in reconcile(cls.trace)}

    def test_membership_grantor_and_independent_reads(self):
        user, team, readers = self.trace[0]["membership"]
        admin = self.trace[0]["operator"]
        history = [r["statement"] for r in self.trace if r["event"] == "sql" and r["exit"] == 0]
        for child, parent in [(user, team), (team, readers)]:
            self.assertIn(f'GRANT "{parent}" TO "{child}"', history)
        self.assertIn(f'ALTER ROLE "{team}" NOINHERIT', history)
        for stage, via, recipient, grantable in [
            ("two_sources", "direct", user, True), ("grant_option_revoked", "direct", user, False),
            ("direct_revoked", "inherited", readers, False), ("inheritance_blocked", "membership_only", readers, False),
            ("schema_blocked", "public", "PUBLIC", False)]:
            self.assertIn(dict(via=via, grantee=recipient, grantor=admin, grantable=grantable), self.rows[stage]["entries"])
        self.assertEqual([r["via"] for r in self.rows["public_revoked"]["entries"]], ["membership_only"])
        for stage, effective, usage in [("baseline", False, True), ("direct_revoked", True, True),
                                        ("inheritance_blocked", False, True), ("public_grant", True, True),
                                        ("schema_blocked", True, False), ("public_revoked", False, False)]:
            self.assertEqual((self.rows[stage]["effective"], self.rows[stage]["schema_usage"]), (effective, usage))

    def test_owner_exceptions_missing_objects_and_cleanup(self):
        owner = self.rows["owner_select_revoked"]
        self.assertEqual((owner["ownership"], owner["effective"], owner["grant_option"], owner["entries"]),
                         ("direct", False, True, []))
        admin = self.rows["superuser"]
        self.assertEqual((admin["superuser"], admin["effective"], admin["grant_option"], admin["entries"]),
                         (True, True, True, []))
        lookups = [r["report"] for r in self.trace if r["event"] == "lookup"]
        self.assertEqual([(r["role_exists"], r["relation_exists"]) for r in lookups if r["status"] == "not_found"],
                         [(False, True), (True, False)])
        self.assertTrue(any(r.get("relation_kind") == "S" and r["status"] == "unsupported" for r in lookups))
        self.assertTrue(any(r["privilege"] == "UPDATE" and not r["effective"] and not r["entries"] for r in lookups))
        sql = [r["statement"] for r in self.trace if r["event"] == "sql" and r["exit"] == 0]
        created = {q.split('"')[1] for q in sql if q.startswith("CREATE ROLE ")}
        dropped = {q.split('"')[1] for q in sql if q.startswith("DROP ROLE ")}
        self.assertEqual(len(created), 5)
        self.assertEqual(created, dropped)
        self.assertIn(f'DROP DATABASE "{self.trace[0]["target"]["database"]}"', sql)

    def test_model_answers_and_rendered_page(self):
        stages = [r["stage"] for r in self.trace if r["event"] == "agent_case"]
        self.assertEqual(stages, ["direct_revoked", "inheritance_blocked", "schema_blocked"])
        sessions = [r for r in self.trace if r["event"] == "session"]
        self.assertEqual(len(sessions), len(stages))
        for session in sessions:
            self.assertEqual(session["environment"], "configured-cluster")
            self.assertIn("privilege-explain", session["tools"])
            self.assertNotIn("grant", session["tools"])
        self.assertEqual(build(self.trace), (ROOT / "demo/权限复核.html").read_text(encoding="utf-8"))

    def test_report_rejects_mismatched_read_or_fabricated_answer(self):
        for event, field, value in [("answer", "model_text", "{}"), ("tool_result", "id", "wrong-id"),
                                    ("sql", "output", "changed")]:
            trace = copy.deepcopy(self.trace)
            row = next(r for r in trace if r["event"] == event and
                       (event != "sql" or (r["statement"].startswith("SELECT id") and r["output"] == "7")))
            row[field] = value
            with self.assertRaises(ValueError):
                build(trace)
