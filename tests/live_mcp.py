"""Optional official-SDK acceptance test on an explicitly selected OpenTenBase lab."""
import argparse
import asyncio
import json
import os
import re
import subprocess
import sys
import uuid
from collections import Counter
from datetime import datetime, timezone
from importlib.metadata import version
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

CLI = Path(__file__).resolve().parents[1] / "skills/opentenbase-ops/scripts/otbctl"


def event(kind, **fields):
    print(json.dumps(dict(event=kind, **fields), ensure_ascii=False), flush=True)


def check(ok, message):
    if not ok:
        raise RuntimeError(message)


def native(argv):
    p = subprocess.run(argv, text=True, stdin=subprocess.DEVNULL, capture_output=True,
                       timeout=int(os.environ.get("OTB_TIMEOUT", "60")), check=True)
    return p.stdout.strip()


def sql(db, command):
    return native([os.environ.get("OTB_PSQL","psql"), "-XwqAt", "-v", "ON_ERROR_STOP=1", "-h", os.environ["PGHOST"],
                   "-p", os.environ["PGPORT"], "-U", os.environ["PGUSER"], "-d", db, "-c", command])


async def call(session, name, **args):
    result = await session.call_tool(name, args)
    payload = result.structuredContent
    event("mcp", name=name, arguments=args, response=payload)
    check(isinstance(payload, dict) and not result.isError and payload.get("ok"), f"{name} 返回错误")
    return payload["result"]


async def ask_placement_agent(target):
    client = Path(__file__).resolve().parents[1] / "demo/agent.py"
    process = await asyncio.create_subprocess_exec(sys.executable, str(client), "--placement",
                                                   target["database"], "public", target["table"])
    check(await process.wait() == 0, "本地模型的分片工单未通过")


async def check_placement(session, target, placement_agent):
    db = target["database"]
    empty = await call(session, "table-placement", **target)
    check(empty["status"] == "counted" and empty["total_rows"] == 0 and empty["catalog_members"] > 0
          and all(n["rows"] == 0 and n["share_pct"] is None for n in empty["nodes"]), "空表落点不符")
    if placement_agent:
        await ask_placement_agent(target)
    for keys in ([1] * 8, list(range(2, 17))):
        values = ", ".join(f"({key}, 'probe')" for key in keys)
        sql(db, "INSERT INTO public.visits VALUES " + values)
        report = await call(session, "table-placement", **target)
        # Independently collect individual rows. This SQL has no aggregate or GROUP BY.
        query = "SELECT event_id, xc_node_id FROM public.visits ORDER BY event_id"
        rows = [list(map(int, row.split("|"))) for row in sql(db, query).splitlines()]
        event("placement_check", inserted_keys=keys, sql=query, rows=rows)
        expected_keys = [1] * 8 if keys[0] == 1 else [1] * 8 + list(range(2, 17))
        check([row[0] for row in rows] == expected_keys, "逐行读回的键与数据集不符")
        counts = Counter(node for _, node in rows)
        observed = {n["node_id"]: n["rows"] for n in report["nodes"] if n["rows"]}
        check(report["total_rows"] == len(rows) and observed == counts and not report["unmapped_node_ids"],
              "工具返回与逐行读回不一致")
        if keys[0] == 1:
            check(len(counts) == 1, "相同分片键被路由到多个 DN")
    if placement_agent:
        await ask_placement_agent(target)
    sql(db, "CREATE TABLE public.replicated (id integer) DISTRIBUTE BY REPLICATION")
    replicated = dict(database=db, table="replicated")
    replica = await call(session, "table-placement", **replicated)
    check(replica["status"] == "unsupported" and replica["locator"] == "R", "复制表被误报为分片行数")
    if placement_agent:
        await ask_placement_agent(replicated)


async def ddl(session, placement_agent=False):
    db = "mcp_course_" + uuid.uuid4().hex[:16]
    target = dict(database=db, table="visits")
    await call(session, "db-create", database=db, apply=True)
    try:
        args = dict(target, columns=["event_id:bigint","note:text"], shard_key="event_id")
        preview = await call(session, "table-create", **args)
        check(preview["mode"] == "preview", "预览模式未生效")
        check(not (await call(session,"table-info",**target))["exists"], "预览后出现表")
        await call(session, "table-create", **args, apply=True)
        info = await call(session, "table-info", **target)
        check(info["distribution"] == {"code":"S","keys":["event_id"]}, "实际分布策略或键不匹配")
        check([(c["name"], c["type"]) for c in info["columns"]] == [("event_id","bigint"),("note","text")],
              "实际列不匹配")
        await check_placement(session, target, placement_agent)
    finally:
        sql("postgres", f'CLEAN CONNECTION TO ALL FOR DATABASE "{db}"')
        sql("postgres", f'DROP DATABASE "{db}"')
        event("cleanup", database=db)


async def catalog_only_inspection(entry):
    # A second observer has the CN connection but no native controller configuration.
    env = dict(os.environ)
    env.pop("OTB_CTL_CONFIG", None)
    params = StdioServerParameters(command=sys.executable, args=[entry, "mcp", "--read-only"], env=env)
    async with stdio_client(params) as streams, ClientSession(*streams) as reader:
        await reader.initialize()
        reply = await reader.call_tool("inspect", {})
        response = reply.structuredContent
        check(not reply.isError and response["ok"], "目录观察者的巡检失败")
        sources = response["result"]["sources"]
        check(not sources["control"]["ok"] and sources["control"]["error"]["code"] == "config"
              and sources["catalog"]["ok"], "目录观察者未取得预期的部分巡检")
        event("catalog_only_inspection", omitted_setting="OTB_CTL_CONFIG", response=response)
        return response["result"]


async def drill(session, name, entry):
    inventory = await call(session, "inspect")
    target = [row for row in inventory["nodes"] if row["name"] == name and row["type"] == "D"
              and row["sources"] == ["control", "catalog"]]
    check(inventory["sources"]["control"].get("state") == "running" and len(target) == 1,
          "演练需要全员在线，控制面和 SQL 目录中的 DN 名称与端点一致")
    baseline = {(r["name"], r["endpoint"]): r["state"] for r in inventory["nodes"] if "control" in r["sources"]}
    expected = baseline.copy()
    expected[name, target[0]["endpoint"]] = "stopped"
    preview = await call(session, "stop", node=name)
    check(preview["mode"] == "preview" and preview["scope"] == "node", "需要单节点预览")
    try:
        stopped = await call(session, "stop", node=name, apply=True)
        check(stopped["mode"] == "applied" and stopped["native"] == {"total": 1, "success": 1, "failed": 0},
              "单节点停机未得到 1/1 确认")
        snapshot = await call(session, "inspect")
        observed = {(r["name"], r["endpoint"]): r["state"] for r in snapshot["nodes"] if "control" in r["sources"]}
        check(snapshot["sources"]["control"]["state"] == "degraded" and observed == expected,
              "部分停机与预期不一致")
        check(any(r["name"] == name and r["sources"] == ["control", "catalog"] and r["state"] == "stopped"
                  for r in snapshot["nodes"]), "未取得停机 DN 的双来源记录")
        partial = await catalog_only_inspection(entry)
        retry = await call(session, "stop", node=name, apply=True)
        check(retry["mode"] == "unchanged", "重试未识别已完成的停机")
    finally:
        await call(session, "start", node=name, apply=True)
        recovered = await call(session, "inspect")
        check(recovered == inventory, "恢复后的节点状态和拓扑与初始快照不一致")
        check(sql("postgres", f"""EXECUTE DIRECT ON ("{name}") 'SELECT 1'""") == "1", "DN SQL 读回失败")
        event("restored", node=name, direct_sql=1)

    samples = dict(before=inventory, during=snapshot, after=recovered)
    review = await call(session, "maintenance-check", node=name, **samples)
    check(review["verdict"] == "met" and all(c["verdict"] == "met" for c in review["checks"].values()),
          "三次巡检未同时满足目标启停、其余节点稳定及目录登记一致")
    # The same observations must contradict a work order for a node that actually stayed up.
    other = next(r["name"] for r in inventory["nodes"] if r["name"] != name and r["type"] == "C")
    control = await call(session, "maintenance-check", node=other, **samples)
    check(control["verdict"] == "violated" and control["checks"]["target_cycle"]["verdict"] == "violated"
          and control["checks"]["other_control_nodes"]["verdict"] == "violated"
          and control["checks"]["catalog"]["verdict"] == "met", "错误目标工单的对照判定不符")


    limited = await call(session, "maintenance-check", node=name, **dict(samples, during=partial))
    check(limited["verdict"] == "inconclusive" and limited["checks"]["target_cycle"]["verdict"] == "inconclusive"
          and limited["checks"]["other_control_nodes"]["verdict"] == "inconclusive"
          and limited["checks"]["catalog"]["verdict"] == "met", "缺少中途控制面时的判定不符")


async def run(args):
    entry = os.environ.get("OTB_LIVE_CLI", str(CLI))
    flags = [] if args.ddl or args.drill_node else ["--read-only"]
    params = StdioServerParameters(command=sys.executable, args=[entry,"mcp",*flags], env=dict(os.environ))
    async with stdio_client(params) as streams, ClientSession(*streams) as session:
        init = await session.initialize()
        tools = (await session.list_tools()).tools
        event("initialize", utc=datetime.now(timezone.utc).isoformat(timespec="seconds"), sdk=version("mcp"), protocol=init.protocolVersion, server=init.serverInfo.name, server_version=init.serverInfo.version, tools=[t.name for t in tools])
        check((await call(session,"status"))["state"] == "running", "需要运行中的实例")
        check(any(n["node_type"] == "D" for n in (await call(session,"nodes"))["nodes"]), "需要分布式实例")
        if args.ddl:
            await ddl(session, args.placement_agent)
        if args.drill_node:
            await drill(session, args.drill_node, entry)
        event("pass")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ddl", action="store_true", help="通过 MCP 创建临时库和分片表，验收后清理")
    parser.add_argument("--drill-node", metavar="DN", help="主动停止并恢复指定的练习 DN")
    parser.add_argument("--placement-agent", action="store_true", help="在临时表清理前运行本地模型落点工单，配合 --ddl")
    opts = parser.parse_args()
    if opts.placement_agent and not opts.ddl:
        parser.error("--placement-agent 需要 --ddl 创建隔离的测试数据")
    if opts.drill_node is not None and not re.fullmatch("[a-z_][a-z0-9_]{0,62}", opts.drill_node):
        parser.error("--drill-node 需要合法的小写 DN 名称")
    asyncio.run(run(opts))
