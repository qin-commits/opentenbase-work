"""Exercise the placement plugin via installed CLI conventions and the JSON boundary."""
import json
import unittest

from harness import Sandbox


class PlacementTest(unittest.TestCase):
    def setUp(self):
        self.box = Sandbox()
        self.addCleanup(self.box.tmp.cleanup)
        self.target = dict(database="postgres", table="events")

    def observed(self, groups, *, members=None, kind="r", locator="S", complete=True):
        if members is None:
            members = [dict(id=5, name="dn_a"), dict(id=-7, name="dn_b")]
        lines = [json.dumps(dict(kind=kind, locator=locator, members=members)), *groups]
        if complete:
            lines.append("OTB_PLACEMENT_END")
        self.box.env["FIXTURE_STDOUT"] = "\n".join(lines)
        return self.box.call("table-placement", **self.target)

    def test_rows_are_sorted_by_signed_id_and_sum_to_visible_total(self):
        code, reply = self.observed(["5|9", "-7|7"])
        self.assertEqual(code, 0, reply)
        result = reply["result"]
        self.assertEqual((result["total_rows"], result["catalog_members"], result["nodes_with_rows"]), (16, 2, 2))
        self.assertEqual(result["nodes"], [dict(node_id=-7, name="dn_b", rows=7, share_pct=43.75),
                                          dict(node_id=5, name="dn_a", rows=9, share_pct=56.25)])
        self.assertEqual(result["unmapped_node_ids"], [])

    def test_unknown_id_and_zero_rows_preserve_different_evidence(self):
        _, reply = self.observed(["5|2", "0|1"])
        result = reply["result"]
        self.assertEqual(result["unmapped_node_ids"], [0])
        self.assertEqual(result["nodes"], [dict(node_id=-7, name="dn_b", rows=0, share_pct=0.0),
                                          dict(node_id=0, name=None, rows=1, share_pct=33.33),
                                          dict(node_id=5, name="dn_a", rows=2, share_pct=66.67)])

    def test_unsupported_has_no_measured_total(self):
        for kind, locator in [("r", "R"), ("p", "S"), ("r", None)]:
            with self.subTest(kind=kind, locator=locator):
                code, reply = self.observed([], kind=kind, locator=locator)
                self.assertEqual(code, 0)
                self.assertEqual(reply["result"], dict(self.target, schema="public", status="unsupported",
                                                       relation_kind=kind, locator=locator))

    def test_empty_table_in_named_schema_and_absent_table_sqlstate(self):
        target = dict(self.target, schema="lab")
        self.assertEqual(self.box.call("table-create", **target, columns=["id:integer"], shard_key="id", apply=True)[0], 0)
        code, reply = self.box.run("table-placement", "--database", "postgres", "--schema", "lab", "--table", "events")
        self.assertEqual(code, 0, reply)
        result = reply["result"]
        self.assertEqual((result["nodes_with_rows"], result["total_rows"], result["nodes"][0]["share_pct"]), (0, 0, None))
        self.assertEqual(self.box.calls()[-1][-4:], ["-d", "postgres", "-f", "-"])
        code, absent = self.box.call("table-placement", **self.target)
        self.assertEqual((code, absent["error"]["details"]["sqlstate"]), (4, "42P01"))

    def test_no_partial_counts_on_malformed_or_incomplete_response(self):
        for groups, opts in [(["-7|1", "-7|3"], {}), (["5|-4"], {}), (["7|0"], {}),
                             (["2147483648|1"], {}), (["1|9223372036854775808"], {}),
                             (["1|1"], {"complete": False}), (["1|1"], {"locator": "R"}),
                             ([], {"members": [dict(id=1, name="a"), dict(id=1, name="b")]}),
                             ([], {"members": [dict(id=True, name="x")]}), ([], {"members": "none"})]:
            with self.subTest(groups=groups, opts=opts):
                code, reply = self.observed(groups, **opts)
                self.assertEqual((code, reply["error"]["code"]), (4, "protocol"))

    def test_validates_identifiers_and_read_only_arguments_before_launch(self):
        for extra in [dict(schema="two.names"), dict(table=""), dict(apply=True)]:
            code, reply = self.box.call("table-placement", **dict(self.target, **extra))
            self.assertEqual((code, reply["error"]["code"]), (2, "input"))
        self.assertEqual(self.box.calls(), [])
