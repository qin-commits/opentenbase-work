"""Create isolated roles and a temporary database, then verify privilege provenance over read-only MCP."""
import argparse
import asyncio
import json
import os
import re
import subprocess
import sys
import uuid
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from live_mcp import CLI, check, event

TABLE = '"audit"."ledger"'


def sql(database, statement, *, role=None, expect_denied=False):
    env = dict(os.environ)
    if role:
        env["PGOPTIONS"] = (env.get("PGOPTIONS", "") + " -c role=" + role).strip()
    cmd = [env.get("OTB_PSQL", "psql"), "-XwqAt", "-v", "ON_ERROR_STOP=1", "-v", "VERBOSITY=verbose",
           "-h", env["PGHOST"], "-p", env["PGPORT"], "-U", env["PGUSER"], "-d", database, "-c", statement]
    proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, env=env,
                          timeout=int(env.get("OTB_TIMEOUT", "60")))
    state = re.search(r"(?:\(|\b)(42501)(?:\)|:)", proc.stderr)
    event("sql", database=database, role=role, statement=statement, exit=proc.returncode,
          output=proc.stdout.strip(), sqlstate=state[1] if state else None)
    if expect_denied:
        check(bool(proc.returncode and state), f"需要 42501，收到 {proc.stderr}")
    else:
        check(proc.returncode == 0, proc.stderr)
    return proc.stdout.strip()


def invoke(entry, operation, arguments, role=None, expected_code=0):
    env = dict(os.environ)
    if role:
        env["PGOPTIONS"] = (env.get("PGOPTIONS", "") + " -c role=" + role).strip()
    request = {"operation": operation, "arguments": arguments}
    process = subprocess.run([sys.executable, entry, "invoke"], input=json.dumps(request), capture_output=True,
                             text=True, timeout=int(env.get("OTB_TIMEOUT", "60")), env=env)
    check(process.returncode == expected_code, process.stdout or process.stderr)
    return json.loads(process.stdout)


def drop_database(name):
    sql("postgres", f'CLEAN CONNECTION TO ALL FOR DATABASE "{name}"')
    sql("postgres", f'DROP DATABASE "{name}"')


async def run(with_agent):
    nonce = uuid.uuid4().hex[:10]
    db = "acl_lab_" + nonce
    subject, middle, readers, auditor, owner = [f"acl_{tag}_{nonce}" for tag in ("user", "team", "readers", "audit", "owner")]
    env = dict(os.environ)
    entry = env.get("OTB_LIVE_CLI", str(CLI))
    env["PGOPTIONS"] = (env.get("PGOPTIONS", "") + " -c role=" + auditor).strip()
    params = StdioServerParameters(command=sys.executable, args=[entry, "mcp", "--read-only"], env=env)
    target = dict(database=db, schema="audit", table="ledger", role=subject, privilege="SELECT")
    client_version = subprocess.check_output([env.get("OTB_PSQL", "psql"), "--version"], text=True).strip()
    event("begin", utc=datetime.now(timezone.utc).isoformat(timespec="seconds"), target=target, auditor=auditor,
          membership=[subject, middle, readers], operator=os.environ["PGUSER"],
          client_version=client_version)
    sql("postgres", "SELECT version()")
    with ExitStack() as cleanup:
        for role in (subject, middle, readers, auditor, owner):
            sql("postgres", f'CREATE ROLE "{role}" NOLOGIN')
            cleanup.callback(sql, "postgres", f'DROP ROLE "{role}"')
        sql("postgres", f'CREATE DATABASE "{db}"')
        cleanup.callback(drop_database, db)
        sql(db, 'CREATE SCHEMA "audit"')
        sql(db, f'CREATE TABLE {TABLE} (id integer) DISTRIBUTE BY SHARD (id)')
        sql(db, f'INSERT INTO {TABLE} VALUES (7)')
        sql(db, f'GRANT USAGE ON SCHEMA "audit" TO "{subject}", "{owner}"')
        sql(db, f'GRANT "{readers}" TO "{middle}"')
        sql(db, f'GRANT "{middle}" TO "{subject}"')
        check(sql(db, "SELECT current_user", role=auditor) == auditor, "审计连接角色不符")
        check(sql(db, """SELECT has_schema_privilege(current_user, 'audit', 'USAGE')""", role=auditor) == "f",
              "审计角色已有模式 USAGE")
        sql(db, f'SELECT id FROM {TABLE}', role=auditor, expect_denied=True)
        async with stdio_client(params) as streams, ClientSession(*streams) as session:
            init = await session.initialize()
            prompts = (await session.list_prompts()).prompts
            check("access-review" in [p.name for p in prompts], "缺少权限工单")
            template = await session.get_prompt("access-review", arguments=target)
            event("prompt", name="access-review", protocol=init.protocolVersion, text=template.messages[0].content.text)

            async def tool(name, args):
                result = await session.call_tool(name, args)
                check(not result.isError, str(result.structuredContent))
                return result.structuredContent["result"]

            async def observe(stage, effective, grant_option, schema_usage, vias, *, role=subject, model=False):
                args = dict(target, role=role)
                report = await tool("privilege-explain", args)
                # The name-based control needs schema USAGE to resolve the table. Run it as the lab operator.
                simple = invoke(entry, "privilege-check", args)["result"]
                event("observation", stage=stage, report=report, privilege_check=simple, privilege_check_by=os.environ["PGUSER"])
                check((report["effective"], report["grant_option"], report["schema_usage"]) ==
                      (effective, grant_option, schema_usage), f"{stage}: 权限或模式核对失败")
                check(simple["effective"] == effective, "独立权限检查不一致")
                check(sorted(e["via"] for e in report["entries"]) == sorted(vias), f"{stage}: ACL 来源不匹配")
                answer = sql(db, f'SELECT id FROM {TABLE}', role=role, expect_denied=not (effective and schema_usage))
                if effective and schema_usage:
                    check(answer == "7", "未读回测试数据")
                if with_agent and model:
                    event("agent_case", stage=stage)
                    client = Path(__file__).resolve().parents[1] / "demo/agent.py"
                    proc = await asyncio.create_subprocess_exec(sys.executable, str(client), "--access", db, "audit",
                                                                "ledger", role, "SELECT", env=env)
                    check(await proc.wait() == 0, "模型权限工单未通过")
                return report

            await observe("baseline", False, False, True, [])
            sql(db, f'GRANT SELECT ON {TABLE} TO "{readers}"')
            sql(db, f'GRANT SELECT ON {TABLE} TO "{subject}" WITH GRANT OPTION')
            direct = await observe("two_sources", True, True, True, ["direct", "inherited"])
            check(any(e["via"] == "direct" and e["grantee"] == subject and e["grantable"] for e in direct["entries"]),
                  "直接转授权项缺失")
            # Transfer SELECT to a role with schema USAGE, then remove this grant before the next observation.
            recipient = dict(target, role=owner)
            def delegate(action, code=0):
                reply = invoke(entry, action, dict(recipient, apply=True), role=subject, expected_code=code)
                event("delegation", role=subject, action=action, target=recipient, exit=code, reply=reply)
                return reply

            delegate("grant")
            forwarded = await tool("privilege-explain", recipient)
            check(any(e["via"] == "direct" and e["grantor"] == subject and e["grantee"] == owner
                      for e in forwarded["entries"]), "未找到实际转授权的授权人")
            event("recipient", report=forwarded)
            check(sql(db, f'SELECT id FROM {TABLE}', role=owner) == "7", "转授后接收方无法读回")
            delegate("revoke")
            sql(db, f'SELECT id FROM {TABLE}', role=owner, expect_denied=True)
            update = await tool("privilege-explain", dict(target, privilege="UPDATE"))
            check(not update["effective"] and not update["entries"], "SELECT 被计入 UPDATE")
            event("lookup", report=update)
            sql(db, f'REVOKE GRANT OPTION FOR SELECT ON {TABLE} FROM "{subject}"')
            await observe("grant_option_revoked", True, False, True, ["direct", "inherited"])
            denied = delegate("grant", code=4)
            check(denied["error"]["code"] == "privilege" and denied["error"]["details"]["sqlstate"] == "01007",
                  "缺少 GRANT OPTION 时未识别数据库的授权告警")
            sql(db, f'SELECT id FROM {TABLE}', role=owner, expect_denied=True)
            sql(db, f'REVOKE SELECT ON {TABLE} FROM "{subject}"')
            inherited = await observe("direct_revoked", True, False, True, ["inherited"], model=True)
            check(inherited["entries"][0]["grantee"] == readers, "继承授权对象错误")
            sql(db, f'ALTER ROLE "{middle}" NOINHERIT')
            await observe("inheritance_blocked", False, False, True, ["membership_only"], model=True)
            sql(db, f'GRANT SELECT ON {TABLE} TO PUBLIC')
            await observe("public_grant", True, False, True, ["public","membership_only"])
            sql(db, f'REVOKE USAGE ON SCHEMA "audit" FROM "{subject}"')
            await observe("schema_blocked", True, False, False, ["public","membership_only"], model=True)
            sql(db, f'REVOKE SELECT ON {TABLE} FROM PUBLIC')
            await observe("public_revoked", False, False, False, ["membership_only"])

            sql(db, f'ALTER TABLE {TABLE} OWNER TO "{owner}"')
            owned = await observe("owner", True, True, True, ["direct"], role=owner)
            check(owned["ownership"] == "direct", "所有者身份缺失")
            sql(db, f'REVOKE SELECT ON {TABLE} FROM "{owner}"')
            await observe("owner_select_revoked", False, True, True, [], role=owner)
            admin = await observe("superuser", True, True, True, [], role=os.environ["PGUSER"])
            check(admin["superuser"], "超级用户证据缺失")
            sql(db, 'CREATE SEQUENCE "audit"."number_series"')
            sequence = await tool("privilege-explain", dict(target, table="number_series"))
            check(sequence["status"] == "unsupported" and sequence["relation_kind"] == "S", "序列分类错误")
            event("lookup", report=sequence)
            for args in (dict(target, role="absent_" + nonce), dict(target, table="absent_" + nonce)):
                report = await tool("privilege-explain", args)
                check(report["status"] == "not_found", "缺失对象分类错误")
                event("lookup", report=report)
    event("pass", database=db)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--agent", action="store_true", help="在三个阶段向本地模型提交 MCP 权限工单")
    asyncio.run(run(parser.parse_args().agent))
