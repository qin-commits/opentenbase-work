import unittest

from harness import Sandbox


class TableCatalog(unittest.TestCase):
    def setUp(self):
        self.box = Sandbox()
        self.addCleanup(self.box.tmp.cleanup)

    def test_absent_then_created_in_named_schema(self):
        table = dict(database="postgres", schema="audit", table="events")
        self.assertEqual(self.box.call("table-info", **table), (0, {
            "ok":True, "operation":"table-info", "result":dict(table, exists=False)}))
        self.box.call("table-create", **table, columns=["note:text","id:bigint"], shard_key="id", apply=True)
        result = self.box.call("table-info", **table)[1]["result"]
        self.assertEqual(result["distribution"], {"code":"S","keys":["id"]})
        self.assertEqual(result["columns"], [{"name":"note","type":"text","not_null":False},
                                             {"name":"id","type":"bigint","not_null":False}])
        self.assertFalse(self.box.call("table-info", database="postgres", table="events")[1]["result"]["exists"])

    def test_unreadable_catalog_is_not_an_absent_table(self):
        table = dict(database="postgres", table="events")
        for output in ("", "{}", '{"locator":"S","keys":["id"],"columns":[]}'):
            self.box.env["FIXTURE_STDOUT"] = output
            code, reply = self.box.call("table-info", **table)
            self.assertEqual((code, reply["error"]["code"]), (4,"protocol"))
