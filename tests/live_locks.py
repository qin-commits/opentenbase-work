"""Build a three-session lock queue in a disposable database and corroborate the read-only MCP report."""
import argparse
import asyncio
import json
import os
import sys
import uuid
from contextlib import AsyncExitStack, ExitStack, asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from live_acl import drop_database, sql
from live_mcp import CLI, check, event, sql as read_sql

TABLE = "public.queue_demo"
SHARE = "AccessShareLock"
EXCLUSIVE = "AccessExclusiveLock"


@asynccontextmanager
async def connection(database, name):
    env = dict(os.environ, PGAPPNAME="course-lock-" + name)
    env["PGOPTIONS"] = (env.get("PGOPTIONS", "") + " -c statement_timeout=120000").strip()
    proc = await asyncio.create_subprocess_exec(env.get("OTB_PSQL", "psql"), "-XwqAt", "-v", "ON_ERROR_STOP=1",
             "-h", env["PGHOST"], "-p", env["PGPORT"], "-U", env["PGUSER"], "-d", database,
             stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, env=env)
    try:
        yield proc
    finally:
        proc.stdin.close()
        try:
            await asyncio.wait_for(proc.wait(), timeout=3)
        except asyncio.TimeoutError:
            proc.terminate()
            await proc.wait()


async def send(proc, name, statement):
    event("session_sql", session=name, statement=statement)
    proc.stdin.write((statement + "\n").encode())
    await proc.stdin.drain()


async def receive(proc, name):
    value = await asyncio.wait_for(proc.stdout.readline(), timeout=20)
    check(bool(value), f"{name} 的 psql 已退出")
    output = value.decode().rstrip()
    event("session_output", session=name, output=output)
    return output


async def ask_agent(stage, database, env):
    client = Path(__file__).resolve().parents[1] / "demo/agent.py"
    event("agent_case", stage=stage, database=database)
    process = await asyncio.create_subprocess_exec(sys.executable, str(client), "--locks", database, env=env)
    try:
        check(await asyncio.wait_for(process.wait(), timeout=90) == 0, "模型工单核对失败")
    finally:
        if process.returncode is None:
            process.terminate()
            await process.wait()
    event("agent_done", stage=stage)


async def prepared_wait(db, nonce, procs, reader_pid, report, agent_env):
    gid = "course_lock_" + nonce
    inspect_gid = ("SELECT gid FROM pg_catalog.pg_prepared_xacts WHERE database=current_database() "
                   f"AND gid='{gid}'")
    holder, reader = procs["holder"], procs["reader"]
    try:
        await send(holder, "holder", f"BEGIN; LOCK TABLE ONLY {TABLE} IN ACCESS EXCLUSIVE MODE; "
                   f"INSERT INTO {TABLE} VALUES (99); PREPARE TRANSACTION '{gid}'; SELECT 'prepared';")
        check(await receive(holder, "holder") == "prepared", "未完成事务准备")
        check(sql(db, inspect_gid) == gid, "没有找到本次准备事务")
        await send(reader, "reader", f"SELECT id FROM {TABLE};")
        probe = f"""SELECT COALESCE(json_agg(row_to_json(x) ORDER BY x.pid),'[]'::json)
                    FROM (SELECT pid, mode, granted FROM pg_catalog.pg_locks WHERE locktype='relation'
                          AND relation='{TABLE}'::regclass AND (pid IS NULL OR pid={reader_pid})
                          AND database=(SELECT oid FROM pg_catalog.pg_database WHERE datname=current_database())) x"""
        deadline = asyncio.get_running_loop().time() + 15
        while True:
            raw = json.loads(await asyncio.to_thread(read_sql, db, probe))
            if any(x["pid"] == reader_pid and not x["granted"] for x in raw):
                break
            check(asyncio.get_running_loop().time() < deadline, "未等到准备事务的读等待")
            await asyncio.sleep(.1)
        result = await report(db)
        event("prepared_wait", gid=gid, native_query=probe, native_rows=raw, result=result)
        check(any(x["pid"] is None and x["granted"] and x["mode"] == EXCLUSIVE for x in raw),
              "未看到准备事务保留的独占锁")
        check(result["waiter_count"] == 1 and result["waiters"][0]["pid"] == reader_pid
              and result["waiters"][0]["blocker_pids"] == [0] and result["prepared_transaction_blocker"]
              and result["terminal_blocker_pids"] == [], "未正确识别无会话 PID 的阻塞者")
        if agent_env is not None:
            await ask_agent("prepared", db, agent_env)
    finally:
        if sql(db, inspect_gid) == gid:
            sql(db, f"ROLLBACK PREPARED '{gid}'")
    check(await receive(reader, "reader") == "7", "回滚准备事务后读取未恢复")
    check(sql(db, inspect_gid) == "" and sql(db, f"SELECT id FROM {TABLE} ORDER BY id") == "7",
          "回滚后的事务目录或数据不符")
    released = await report(db)
    check(released["waiter_count"] == 0 and not released["prepared_transaction_blocker"], "准备事务仍在阻塞")
    event("prepared_released", gid=gid, result=released)


async def run(with_agent, with_prepared):
    nonce = uuid.uuid4().hex[:10]
    db, auditor = "lock_lab_" + nonce, "lock_audit_" + nonce
    entry = os.environ.get("OTB_LIVE_CLI", str(CLI))
    event("begin", utc=datetime.now(timezone.utc).isoformat(timespec="seconds"), database=db, auditor=auditor,
          version=read_sql("postgres", "SELECT version()"))
    with ExitStack() as cleanup:
        sql("postgres", f'CREATE ROLE "{auditor}" NOLOGIN')
        cleanup.callback(sql, "postgres", f'DROP ROLE "{auditor}"')
        sql("postgres", f'CREATE DATABASE "{db}"')
        cleanup.callback(drop_database, db)
        sql(db, f"CREATE TABLE {TABLE} (id integer) DISTRIBUTE BY SHARD (id)")
        sql(db, f"INSERT INTO {TABLE} VALUES (7)")
        check(sql(db, "SELECT current_user", role=auditor) == auditor, "观察角色错误")
        sql(db, f"SELECT id FROM {TABLE}", role=auditor, expect_denied=True)

        env = dict(os.environ)
        env["PGOPTIONS"] = (env.get("PGOPTIONS", "") + " -c role=" + auditor).strip()
        params = StdioServerParameters(command=sys.executable, args=[entry, "mcp", "--read-only"], env=env)
        async with AsyncExitStack() as stack:
            streams = await stack.enter_async_context(stdio_client(params))
            mcp = await stack.enter_async_context(ClientSession(*streams))
            init = await mcp.initialize()
            tools = (await mcp.list_tools()).tools
            check(any(t.name == "lock-waits" and t.annotations.readOnlyHint for t in tools), "缺少只读工具")
            event("mcp_session", protocol=init.protocolVersion, read_only=True, role=auditor)
            procs, pids = {}, {}
            for name in ("holder", "maintenance", "reader"):
                proc = await stack.enter_async_context(connection(db, name))
                procs[name] = proc
                await send(proc, name, "SELECT pg_backend_pid();")
                pids[name] = int(await receive(proc, name))
            h, m, r = (pids[k] for k in ("holder", "maintenance", "reader"))
            check(len({h,m,r}) == 3, "需要三个独立的后端")
            event("clients", pids=pids)
            probe = f"""SELECT COALESCE(json_agg(row_to_json(x) ORDER BY x.pid,x.mode),'[]'::json)
                        FROM (SELECT pid,mode,granted FROM pg_catalog.pg_locks
                              WHERE locktype='relation' AND relation='{TABLE}'::regclass
                              AND database=(SELECT oid FROM pg_catalog.pg_database WHERE datname=current_database())
                              AND pid IN ({h},{m},{r})) x"""

            async def report(database):
                response = await mcp.call_tool("lock-waits", {"database": database})
                check(not response.isError, str(response.structuredContent))
                return response.structuredContent["result"]

            async def observe(stage, locks, edges, terminals):
                # Wait for the native table-level request, independently of the tool under test.
                deadline = asyncio.get_running_loop().time() + 15
                while True:
                    raw = json.loads(await asyncio.to_thread(read_sql, db, probe))
                    if {(x["pid"], x["mode"], x["granted"]) for x in raw} == set(locks):
                        break
                    check(asyncio.get_running_loop().time() < deadline, f"{stage}: 未等到预期的表锁 {raw}")
                    await asyncio.sleep(.1)
                result = await report(db)
                event("observation", stage=stage, database=db, native_query=probe, native_rows=raw, result=result)
                check(result["waiter_count"] == len(edges) and not result["truncated"], "等待数量异常")
                check({w["pid"]: w["blocker_pids"] for w in result["waiters"]} == edges, f"{stage}: 阻塞边不符")
                check(result["terminal_blocker_pids"] == terminals, "等待链终点不符")
                for waiter in result["waiters"]:
                    pending = {mode for pid, mode, granted in locks if pid == waiter["pid"] and not granted}
                    check(pending == {v["mode"] for v in waiter["requests"] if v["lock_type"] == "relation"}, "请求模式不符")

            await observe("clear", [], {}, [])
            await send(procs["holder"], "holder", f"BEGIN; SELECT id FROM {TABLE};")
            check(await receive(procs["holder"], "holder") == "7", "先行事务未读到测试数据")
            await observe("held", [(h, SHARE, True)], {}, [])
            await send(procs["maintenance"], "maintenance",
                       f"BEGIN; LOCK TABLE ONLY {TABLE} IN ACCESS EXCLUSIVE MODE; SELECT 'acquired';")
            await observe("writer_wait", [(h, SHARE, True), (m, EXCLUSIVE, False)], {m:[h]}, [h])
            await send(procs["reader"], "reader", f"BEGIN; SELECT id FROM {TABLE};")
            await observe("queue", [(h, SHARE, True), (m, EXCLUSIVE, False), (r, SHARE, False)],
                          {m:[h], r:[m]}, [h])
            if env.get("OTB_CTL_CONFIG"):
                status = await mcp.call_tool("status", {})
                check(not status.isError, str(status.structuredContent))
                event("cluster_status", stage="queue", response=status.structuredContent)
            other = await report("postgres")
            event("other_database", result=other)
            check(not ({h,m,r} & {w["pid"] for w in other["waiters"]}), "其他数据库混入本次会话")
            if with_agent:
                await ask_agent("queue", db, env)
            await send(procs["holder"], "holder", "ROLLBACK; SELECT 'released';")
            check(await receive(procs["holder"], "holder") == "released", "先行事务没有释放")
            check(await receive(procs["maintenance"], "maintenance") == "acquired", "维护事务没有取得锁")
            await observe("handoff", [(m, EXCLUSIVE, True), (r, SHARE, False)], {r:[m]}, [m])
            await send(procs["maintenance"], "maintenance", "ROLLBACK; SELECT 'released';")
            check(await receive(procs["maintenance"], "maintenance") == "released", "维护事务没有释放")
            check(await receive(procs["reader"], "reader") == "7", "排队的读取没有恢复")
            await observe("reader_resumed", [(r, SHARE, True)], {}, [])
            await send(procs["reader"], "reader", "ROLLBACK; SELECT 'released';")
            check(await receive(procs["reader"], "reader") == "released", "查询事务没有释放")
            await observe("finished", [], {}, [])
            if with_prepared:
                await prepared_wait(db, nonce, procs, r, report, env if with_agent else None)
    event("pass", database=db)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--agent", action="store_true", help="队列稳定时运行本地模型的锁等待工单")
    parser.add_argument("--prepared", action="store_true", help="在临时库内验证已准备事务造成的阻塞和回滚恢复")
    args = parser.parse_args()
    asyncio.run(run(args.agent, args.prepared))
