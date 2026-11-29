"""Check the public privilege evidence contract and its guarded model answers."""
import json
import sys
import unittest

from harness import ROOT, Sandbox

sys.path.insert(0, str(ROOT / "demo"))
import access_review


class AccessReview(unittest.TestCase):
    def setUp(self):
        self.box = Sandbox()
        self.addCleanup(self.box.tmp.cleanup)
        self.target = dict(database="postgres", table="events", role="reader", privilege="SELECT")

    def test_direct_grant_and_revoke(self):
        self.box.call("table-create", database="postgres", table="events", columns=["id:integer"], apply=True)
        self.box.call("role-create", role="reader", apply=True)
        for action, effective, origin in [(None, False, "default"), ("grant", True, "explicit"), ("revoke", False, "explicit")]:
            if action:
                self.assertEqual(self.box.call(action, **self.target, apply=True)[0], 0)
            rc, res = self.box.call("privilege-explain", **self.target)
            self.assertEqual(rc, 0, res)
            report = res["result"]
            self.assertEqual((report["effective"], report["grant_option"], report["schema_usage"], report["acl_origin"]),
                             (effective, False, True, origin))
            self.assertEqual(report["entries"], [dict(via="direct", grantee="reader", grantor="course", grantable=False)] if effective else [])
            self.assertEqual(self.box.call("privilege-check", **self.target)[1]["result"]["effective"], effective)

    def test_missing_role_and_relation_do_not_imply_denied(self):
        code, reply = self.box.run("privilege-explain", "--database", "postgres", "--table", "events",
                                   "--role", "reader", "--privilege", "SELECT")
        self.assertEqual(code, 0)
        self.assertEqual(reply["result"], dict(self.target, schema="public", status="not_found",
                                               role_exists=False, relation_exists=False))

    def test_invalid_target_rejected_before_native_call(self):
        for extra in [dict(privilege="ALL"), dict(role="public"), dict(schema="a.b"), dict(apply=True)]:
            code, reply = self.box.call("privilege-explain", **dict(self.target, **extra))
            self.assertEqual((code, reply["error"]["code"]), (2, "input"))
        self.assertEqual(self.box.calls(), [])

    def test_unavailable_source_is_not_a_negative_answer(self):
        self.box.env.pop("PGHOST")
        code, reply = self.box.call("privilege-explain", **self.target)
        self.assertEqual((code, reply["error"]["code"]), (3, "config"))

    def test_invalid_catalog_payload_reports_protocol_failure(self):
        for data in [None, {"status":"explained"}, {"status":"unsupported","relation_kind":"r"},
                     {"status":"not_found","role_exists":True,"relation_exists":True},
                     {"status":"not_found","role_exists":1,"relation_exists":False}]:
            self.box.env["FIXTURE_STDOUT"] = json.dumps(data)
            code, reply = self.box.call("privilege-explain", **self.target)
            self.assertEqual((code, reply["error"]["code"]), (4, "protocol"))

    def test_model_rejects_dormant_membership_duplicates_and_invented_flags(self):
        obs = {"privilege-explain": dict(status="explained", effective=True, grant_option=False,
                                         schema_usage=False, entries=[{"via":"public"},{"via":"membership_only"}])}
        good = dict(effective=True, grant_option=False, schema_usage=False, acl_routes=["public"])
        self.assertEqual(access_review.verify(json.dumps(good), obs), good)
        for diff in [dict(acl_routes=["public", "inherited"]), dict(acl_routes=["public", "public"]),
                     dict(acl_routes=[]), dict(schema_usage=True), dict(effective=1)]:
            with self.assertRaises(ValueError):
                access_review.verify(json.dumps(dict(good, **diff)), obs)
        unknown = dict.fromkeys(good)
        for status in ("not_found", "unsupported"):
            obs = {"privilege-explain":{"status":status}}
            self.assertEqual(access_review.verify(json.dumps(unknown), obs), unknown)
            with self.assertRaises(ValueError):
                access_review.verify(json.dumps(dict(unknown, effective=False)), obs)

    def test_answer_bounds_count_distinct_active_sources(self):
        report = dict(status="explained", effective=True, grant_option=False, schema_usage=True,
                      entries=[dict(via=via, grantee=grantee) for via, grantee in
                               [("inherited", "a"), ("inherited", "b"), ("membership_only", "c"), ("public", "PUBLIC")]])
        obs = {"privilege-explain": report}
        bounds = access_review.schema(obs)["properties"]["acl_routes"]
        self.assertEqual((bounds["minItems"], bounds["maxItems"]), (2, 2))
        self.assertEqual(set(bounds["items"]["enum"]), {"direct", "public", "inherited"})
        answer = dict(effective=True, grant_option=False, schema_usage=True, acl_routes=["public", "inherited"])
        self.assertEqual(access_review.verify(json.dumps(answer), obs), answer)
        self.assertIn('"active": false', access_review.observation(report))
