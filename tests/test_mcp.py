"""Wire-level integration tests. Install the optional official SDK to run these."""
import asyncio
import json
import subprocess
import sys
import unittest
from contextlib import asynccontextmanager
from importlib.util import find_spec

from harness import CLI, Sandbox

if find_spec("mcp"):
    from mcp import ClientSession, McpError, StdioServerParameters
    from mcp.client.stdio import stdio_client


@unittest.skipUnless(find_spec("mcp"), "optional MCP SDK; see README for the full test command")
class MCPTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.box = Sandbox()
        self.addCleanup(self.box.tmp.cleanup)

    @asynccontextmanager
    async def session(self, *flags):
        params = StdioServerParameters(command=sys.executable, args=[str(CLI), "mcp", *flags], env=self.box.env)
        async with stdio_client(params) as streams, ClientSession(*streams) as session:
            init = await session.initialize()
            self.server_version = init.serverInfo.version
            self.assertEqual(init.serverInfo.name, "opentenbase-ops")
            yield session

    async def test_read_only_enforced_on_server(self):
        async with self.session("--read-only") as session:
            catalog = await session.list_tools()
            self.assertEqual({t.name for t in catalog.tools}, {"status","nodes","logs","log-follow","lock-waits","privilege-check","privilege-explain","table-info","table-placement","inspect","compare","maintenance-check"})
            self.assertTrue(all(t.annotations.readOnlyHint for t in catalog.tools))
            # A caller can send an unadvertised name, so listing alone is insufficient.
            denied = await session.call_tool("stop", {"apply": True})
            self.assertTrue(denied.isError)
            self.assertEqual(denied.structuredContent["error"]["code"], "unavailable")
            self.assertEqual(self.box.calls(), [])
            status = await session.call_tool("status", {})
            self.assertFalse(status.isError)
            self.assertEqual(status.structuredContent["result"]["state"], "running")

    async def test_access_prompt_discovery_validation_and_read_only_call(self):
        args = dict(database="postgres", table="events", role="reader", privilege="SELECT")
        async with self.session("--read-only") as session:
            prompts = (await session.list_prompts()).prompts
            review, = [p for p in prompts if p.name == "access-review"]
            self.assertEqual({a.name for a in review.arguments if a.required}, set(args))
            reply = await session.get_prompt(review.name, arguments=args)
            self.assertIn('"schema": "public"', reply.messages[0].content.text)
            for name, target in [("other", args), (review.name, dict(args, privilege="ALL")),
                                 (review.name, dict(args, apply="true"))]:
                with self.assertRaises(McpError):
                    await session.get_prompt(name, arguments=target)
            self.assertEqual(self.box.calls(), [])
            result = await session.call_tool("privilege-explain", args)
            self.assertFalse(result.isError)
            code, cli = await asyncio.to_thread(self.box.call, "privilege-explain", **args)
            self.assertEqual(code, 0)
            self.assertEqual(result.structuredContent, cli)

    async def test_registry_preview_apply_and_catalog(self):
        async with self.session() as session:
            tools = (await session.list_tools()).tools
            self.assertEqual(len(tools), 19)
            for tool in tools:
                code, schema = await asyncio.to_thread(self.box.run, "schema", tool.name)
                self.assertEqual(code, 0)
                for key in ("properties", "required", "additionalProperties"):
                    self.assertEqual(tool.inputSchema[key], schema[key])
            args = dict(database="postgres", table="events", columns=["id:bigint","message:text"], shard_key="id")
            result = await session.call_tool("table-create", args)
            self.assertEqual(result.structuredContent, self.box.call("table-create", **args)[1])
            self.assertEqual(self.box.calls(), [])
            await session.call_tool("table-create", dict(args, apply=True))
            result = await session.call_tool("table-info", {"database":"postgres","table":"events"})
            self.assertEqual(result.structuredContent["result"]["distribution"], {"code":"S","keys":["id"]})
            self.assertEqual(json.loads(result.content[0].text), result.structuredContent)

    async def test_placement_accepts_read_only_session_and_retains_error_class(self):
        target = {"database": "postgres", "table": "events"}
        self.assertEqual((await asyncio.to_thread(self.box.call, "table-create", **target,
                                                 columns=["id:integer"], shard_key="id", apply=True))[0], 0)
        async with self.session("--read-only") as reader:
            result = await reader.call_tool("table-placement", target)
            self.assertFalse(result.isError)
            self.assertEqual(result.structuredContent, (await asyncio.to_thread(self.box.call, "table-placement", **target))[1])
            missing = await reader.call_tool("table-placement", dict(target, table="absent"))
            self.assertTrue(missing.isError)
            self.assertEqual(missing.structuredContent["error"]["details"]["sqlstate"], "42P01")

    async def test_node_scope_and_read_only_inspection_over_stdio(self):
        async with self.session() as admin, self.session("--read-only") as reader:
            plan = await admin.call_tool("stop", {"node": "dn01"})
            self.assertEqual(plan.structuredContent["result"]["scope"], "node")
            denied = await reader.call_tool("stop", {"node": "dn01", "apply": True})
            self.assertTrue(denied.isError)
            self.assertEqual(self.box.calls(), [])
            await admin.call_tool("stop", {"node": "dn01", "apply": True})
            observed = (await reader.call_tool("inspect", {})).structuredContent["result"]
            dn, = [r for r in observed["nodes"] if r["name"] == "dn01"]
            self.assertEqual((dn["state"], dn["type"], dn["sources"]), ("stopped", "D", ["control", "catalog"]))
            retry = await admin.call_tool("stop", {"node": "dn01", "apply": True})
            self.assertEqual(retry.structuredContent["result"]["mode"], "unchanged")
            recovered = await admin.call_tool("start", {"node": "dn01", "apply": True})
            self.assertEqual(recovered.structuredContent["result"]["status"]["state"], "running")

    async def test_read_only_compare_from_two_observations(self):
        async with self.session("--read-only") as reader:
            before = (await reader.call_tool("inspect", {})).structuredContent["result"]
            code, _ = await asyncio.to_thread(self.box.call, "stop", node="dn01", apply=True)
            self.assertEqual(code, 0)
            after = (await reader.call_tool("inspect", {})).structuredContent["result"]
            calls = self.box.calls()
            payload = {"before": before, "after": after}
            diff = await reader.call_tool("compare", payload)
            self.assertFalse(diff.isError)
            code, reply = await asyncio.to_thread(self.box.call, "compare", **payload)
            self.assertEqual(code, 0)
            self.assertEqual(diff.structuredContent, reply)
            self.assertEqual([r["name"] for r in diff.structuredContent["result"]["changes"]], ["dn01"])
            invalid = await reader.call_tool("compare", dict(payload, before=str(self.box.path / "state.json")))
            self.assertTrue(invalid.isError)
            self.assertEqual(invalid.structuredContent["error"]["code"], "input")
            self.assertEqual(self.box.calls(), calls)

    async def test_slow_command_keeps_protocol_responsive(self):
        wrapper = self.box.path / "slow-status"
        started = self.box.path / "started"
        finish = self.box.path / "finish"
        wrapper.write_text("#!" + sys.executable + "\nimport time\nfrom pathlib import Path\n"
                           + f"Path({str(started)!r}).touch()\n"
                           + f"while not Path({str(finish)!r}).exists(): time.sleep(0.02)\n"
                           + 'print("[Result] Total: 1, Running: 1, Stopped: 0, Unknown: 0")\n')
        wrapper.chmod(0o755)
        self.box.env.update(OTB_CTL=str(wrapper), OTB_TIMEOUT="6")
        async with self.session("--read-only") as session:
            slow = asyncio.create_task(session.call_tool("status", {}))
            try:
                for _ in range(100):
                    if started.exists():
                        break
                    await asyncio.sleep(.02)
                self.assertTrue(started.exists())
                await asyncio.wait_for(session.send_ping(), timeout=2)
                self.assertFalse(slow.done())
            finally:
                finish.touch()
            answer = await slow
            self.assertEqual(answer.structuredContent["result"]["running"], 1)

    async def test_error_then_reuse_same_connection(self):
        async with self.session() as session:
            invalid = await session.call_tool("logs", {"lines":0})
            self.assertTrue(invalid.isError)
            self.assertEqual(invalid.structuredContent["error"]["details"]["field"], "lines")
            duplicate = await session.call_tool("db-create", {"database":"postgres","apply":True})
            self.assertTrue(duplicate.isError)
            self.assertEqual(duplicate.structuredContent["error"]["details"]["sqlstate"], "42P04")
            logs = await session.call_tool("logs", {"contains":"WARNING"})
            self.assertEqual(logs.structuredContent["result"]["lines"], ["WARNING slow query"])

    async def test_lock_waits_matches_invoke_and_rejects_mutation_arguments(self):
        async with self.session("--read-only") as session:
            args = {"database":"postgres"}
            result = await session.call_tool("lock-waits", args)
            self.assertFalse(result.isError)
            code, expected = await asyncio.to_thread(self.box.call, "lock-waits", **args)
            self.assertEqual((code, result.structuredContent), (0, expected))
            before = self.box.calls()
            invalid = await session.call_tool("lock-waits", dict(args, apply=True))
            self.assertTrue(invalid.isError)
            self.assertEqual(invalid.structuredContent["error"]["code"], "input")
            self.assertEqual(self.box.calls(), before)

    async def test_log_follow_cursor_survives_stdio_restart(self):
        async with self.session("--read-only") as first:
            args = {"cursor":"end","contains":"告警"}
            result = await first.call_tool("log-follow", args)
            self.assertFalse(result.isError)
            cursor = result.structuredContent["result"]["next_cursor"]
        with (self.box.path/"node.log").open("a",encoding="utf-8") as log:
            log.write("新告警\n")
        async with self.session("--read-only") as second:
            result = await second.call_tool("log-follow", dict(args, cursor=cursor))
            self.assertFalse(result.isError)
            self.assertEqual([r["text"] for r in result.structuredContent["result"]["records"]], ["新告警"])
            rejected = await second.call_tool("log-follow", {"cursor":cursor, "contains":"另一条件"})
            self.assertTrue(rejected.isError)
            self.assertEqual(rejected.structuredContent["error"]["code"], "input")

    async def test_read_only_maintenance_check_with_archived_samples_and_invalid_target(self):
        from harness import ROOT
        sys.path.insert(0, str(ROOT / "demo"))
        from build_walkthrough import maintenance_request, read_data
        args = maintenance_request(read_data()[0])["arguments"]
        async with self.session("--read-only") as reader:
            version = subprocess.check_output([sys.executable, str(CLI), "--version"], text=True).strip()
            self.assertEqual(version, "otbctl " + self.server_version)
            result = await reader.call_tool("maintenance-check", args)
            code, direct = await asyncio.to_thread(self.box.call, "maintenance-check", **args)
            self.assertEqual((result.isError, code, result.structuredContent), (False, 0, direct))
            self.assertEqual(direct["result"]["verdict"], "met")
            invalid = await reader.call_tool("maintenance-check", dict(args, node=""))
            self.assertTrue(invalid.isError)
            wrong = await reader.call_tool("maintenance-check", dict(args, node="cn0001"))
            self.assertFalse(wrong.isError)
            self.assertEqual(wrong.structuredContent["result"]["verdict"], "violated")
            self.assertEqual(self.box.calls(), [])
