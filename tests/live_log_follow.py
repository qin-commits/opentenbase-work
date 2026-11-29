"""Verify installed log-follow against physical records written by the local CN logging collector."""
import argparse
import asyncio
import base64
import json
import os
import subprocess
import sys
import tempfile
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from live_mcp import CLI, check, event, sql


def collector():
    result = json.loads(sql("postgres", """SELECT json_build_object('node',current_setting('pgxc_node_name'),
        'data',current_setting('data_directory'),'file',coalesce(pg_current_logfile('stderr'),pg_current_logfile('csvlog')),
        'pattern',current_setting('log_filename'),'version',version())"""))
    check(bool(result["file"]), "需要启用 logging_collector 的 stderr 或 csvlog 日志")
    return result, Path(result["data"]) / result["file"]


def log_warning(marker, number):
    # Split the nonce in SQL so even statement logging cannot masquerade as a matching warning.
    middle = len(marker)//2
    statement = ("SET client_min_messages=error; SET log_min_messages=warning; DO $body$ BEGIN "
                 f"RAISE WARNING '%', '{marker[:middle]}' || '{marker[middle:]} / {number} 中文'; END $body$")
    sql("postgres", statement)
    event("warning", number=number, statement=statement)


async def run(rotate):
    entry = os.environ.get("OTB_LIVE_CLI", str(CLI))
    marker = "otb_log_" + uuid.uuid4().hex[:12]
    info, active = collector()
    event("begin", utc=datetime.now(timezone.utc).isoformat(timespec="seconds"), marker=marker, collector=info)
    with tempfile.TemporaryDirectory() as temp:
        alias = Path(temp)/"active.log"
        alias.symlink_to(active)
        env = dict(os.environ, OTB_LOG_FILE=str(alias))

        checkpoint = Path(temp)/"checkpoint.json"
        consumer_entry = Path(__file__).resolve().parents[1]/"demo/follow_logs.py"

        def consumer(stage, expected_exit=0, *options):
            previous = checkpoint.read_bytes() if checkpoint.exists() else None
            proc = subprocess.run([sys.executable,str(consumer_entry),"--checkpoint",str(checkpoint),
                                   "--max-pages","1","--lines","1","--contains",marker,*options],
                                  env=env,capture_output=True,text=True,timeout=30)
            check(proc.returncode==expected_exit,proc.stderr or proc.stdout)
            output = [json.loads(l) for l in proc.stdout.splitlines()]
            current = checkpoint.read_bytes()
            if expected_exit:
                check(previous==current, "重定位前检查点被改写")
            else:
                check(json.loads(current)["cursor"]==output[-1]["result"]["next_cursor"], "检查点与输出页不符")
            event("consumer",stage=stage,exit=proc.returncode,output=output,checkpoint=json.loads(current))
            return output

        @asynccontextmanager
        async def session():
            params = StdioServerParameters(command=sys.executable, args=[entry,"mcp","--read-only"], env=env)
            async with stdio_client(params) as streams, ClientSession(*streams) as client:
                init = await client.initialize()
                tools = (await client.list_tools()).tools
                check(any(t.name == "log-follow" and t.annotations.readOnlyHint for t in tools), "缺少只读工具")
                event("session", protocol=init.protocolVersion)
                yield client

        async def page(client, stage, cursor, limit=1):
            args = {"cursor":cursor,"contains":marker,"lines":limit}
            response = await client.call_tool("log-follow",args)
            check(not response.isError,str(response.structuredContent))
            result = response.structuredContent["result"]
            event("page",stage=stage,arguments=args,result=result)
            return result

        def witness(result, expected):
            rows = result["records"]
            check(len(rows)==1, "预期一条物理日志记录")
            row = rows[0]
            with active.open("rb") as f:
                stat = os.fstat(f.fileno())
                native_id = f"{stat.st_dev:x}.{stat.st_ino:x}"
                check(native_id == result["source_id"], "工具报告与原文件身份不符")
                f.seek(row["start"])
                raw = f.read(row["end"]-row["start"])
                check(raw.endswith(b"\n") and raw[:-1].removesuffix(b"\r").decode("utf-8","replace")==row["text"],
                      "按原生文件偏移读回的内容不符")
            check(f"{marker} / {expected} 中文" in row["text"], "告警编号不符")
            event("bytes",number=expected,file=active.name,source_id=native_id,start=row["start"],end=row["end"],
                  raw_base64=base64.b64encode(raw).decode("ascii"))

        async def wait_written(number, start):
            needle = f"{marker} / {number} 中文".encode()
            deadline = asyncio.get_running_loop().time()+10
            with active.open("rb") as log:
                log.seek(start)
                carry = b""
                while asyncio.get_running_loop().time() < deadline:
                    data = carry + log.read(65536)
                    if needle in data and b"\n" in data.split(needle,1)[1]:
                        return
                    carry = data[-(len(needle)+1024):]
                    await asyncio.sleep(.05)
            raise RuntimeError("日志收集器未写出完整测试标记")

        async with session() as client:
            baseline = await page(client,"baseline","end")
            check(not baseline["records"] and baseline["status"]=="ok", "末尾基线不符")
            first_cursor = baseline["next_cursor"]
            consumer("baseline",0,"--initial","end")
            for n in (1,2):
                log_warning(marker,n)
            await wait_written(2,baseline["next_offset"])
            first = await page(client,"first",first_cursor)
            witness(first,1)
            cli_first = consumer("first")[-1]["result"]
            check(cli_first["records"]==first["records"] and cli_first["next_cursor"]==first["next_cursor"],
                  "CLI 与 MCP 首条结果不一致")
            check(first["has_more"],"第二条已写完，应该能继续取页")
            again = await page(client,"retry",first_cursor)
            check(again["records"]==first["records"] and again["next_cursor"]==first["next_cursor"],"重试结果变化")
        async with session() as client:
            second = await page(client,"resume",first["next_cursor"])
            witness(second,2)
            cli_second = consumer("resume")[-1]["result"]
            check(cli_second["records"]==second["records"] and cli_second["next_cursor"]==second["next_cursor"],
                  "CLI 与 MCP 续读结果不一致")
            idle = await page(client,"idle",second["next_cursor"])
            check(not idle["records"] and not idle["has_more"],"空闲轮询重复输出")
            if rotate:
                before = active.stat()
                await asyncio.sleep(1.1)
                check(sql("postgres","SELECT pg_rotate_logfile()")=="t","日志轮转信号未送达")
                deadline = asyncio.get_running_loop().time()+12
                while asyncio.get_running_loop().time()<deadline:
                    next_info, new_file = collector()
                    if new_file.is_file():
                        stat = new_file.stat()
                        if (stat.st_dev,stat.st_ino)!=(before.st_dev,before.st_ino):
                            break
                    await asyncio.sleep(.1)
                else:
                    raise RuntimeError("未观测到新文件身份，请核对收集器轮转命名设置")
                event("rotation", old_file=info["file"],new_file=next_info["file"])
                active = new_file
                replacement = alias.with_suffix(".next")
                replacement.symlink_to(active)
                replacement.replace(alias)
                stale = await page(client,"stale",idle["next_cursor"])
                check(stale["status"]=="reset_required" and stale["reason"]=="replaced"
                      and stale["next_cursor"] is None and not stale["records"], "轮转结果不符")
                consumer("stale",4)
                log_warning(marker,3)
                await wait_written(3,0)
                third = await page(client,"new_file","begin")
                witness(third,3)
                recovered = consumer("new_file",0,"--on-reset","begin")
                check([item["event"] for item in recovered]==["reset_required","page"]
                      and recovered[-1]["result"]["records"]==third["records"], "轮转后 CLI 恢复与 MCP 不一致")
                check(third["source_id"]!=first["source_id"],"新文件身份不符")
    event("pass", marker=marker, rotated=rotate)


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rotate", action="store_true", help="向当前 CN 的日志收集器发送一次轮转信号")
    asyncio.run(run(parser.parse_args().rotate))
