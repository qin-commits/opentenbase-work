#!/usr/bin/env python3
"""Recreate the recorded demonstration in a fresh temporary fixture."""
import json
import shlex
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
from harness import Sandbox


def main():
    box = Sandbox()
    print("# OpenTenBase Agent 运维演示记录\n")
    print("记录时间", datetime.now().astimezone().isoformat(timespec="seconds"))
    print("\n运行方式为隔离进程演示。CLI、JSON 输入输出、日志文件和安装脚本均为实际代码。"
          "本次演示中 psql 与 opentenbase_ctl 由本地有状态替身提供，地址使用 .invalid 测试域名。")
    print("\n状态汇总含一个 GTM。SQL 节点目录展示 CN 和 DN。\n")
    def show(title, operation, arguments, expected, code=0, cli=None):
        print(f"## {title}\n\n```console")
        if cli:
            print("$ otbctl", shlex.join(cli))
            rc, reply = box.run(*cli)
        else:
            req = json.dumps(dict(operation=operation, arguments=arguments), ensure_ascii=False)
            print("$ printf '%s\\n'", shlex.quote(req), "| otbctl invoke")
            rc, reply = box.run("invoke", raw=req)
        print(json.dumps(reply, ensure_ascii=False))
        print(f"[exit {rc}]\n```\n")
        if rc != code or not expected(reply):
            raise RuntimeError(f"演示断言失败 {title}")

    def applied(reply):
        return reply["ok"] and reply["result"]["mode"] == "applied"

    table = dict(database="course_ops", table="events")
    acl = dict(table, role="course_reader", privilege="SELECT")
    ddl = dict(table, columns=["id:bigint", "message:text"], shard_key="id")
    try:
        show("集群初始状态", "status", {}, lambda r: r["result"]["running"] == 3, cli=["status"])
        show("从协调节点列出拓扑", "nodes", {}, lambda r: len(r["result"]["nodes"]) == 2)
        show("预览指定 DN 的停机范围", "stop", {"node": "dn01"},
             lambda r: r["result"]["scope"] == "node", cli=["stop", "--node", "dn01"])
        show("只停止指定 DN", "stop", {"node": "dn01", "apply": True},
             lambda r: r["result"]["native"]["total"] == 1)
        show("在控制面与 SQL 目录中核对停机 DN", "inspect", {},
             lambda r: any(n["name"] == "dn01" and n["sources"] == ["control", "catalog"]
                           and n["state"] == "stopped" for n in r["result"]["nodes"]))
        show("重复停机并读取当前状态", "stop", {"node": "dn01", "apply": True},
             lambda r: r["result"]["mode"] == "unchanged")
        show("恢复指定 DN", "start", {"node": "dn01", "apply": True},
             lambda r: r["result"]["status"]["running"] == 3)
        show("创建练习数据库", "db-create", {"database": "course_ops", "apply": True}, applied)
        show("预览分布表的 SQL", "table-create", ddl, lambda r: r["result"]["mode"] == "preview")
        show("在建表前读取实际目录", "table-info", table, lambda r: r["result"]["exists"] is False)
        show("执行建表", "table-create", dict(ddl, apply=True), applied)
        show("从系统目录核对分片键", "table-info", table,
             lambda r: r["result"]["distribution"] == {"code":"S","keys":["id"]})
        show("创建只承载授权的组角色", "role-create", {"role": "course_reader", "apply": True}, applied)
        show("授予 SELECT", "grant", dict(acl, apply=True), applied)
        show("读取有效权限", "privilege-check", acl, lambda r: r["result"]["effective"] is True)
        show("回收 SELECT", "revoke", dict(acl, apply=True), applied)
        show("复核回收结果", "privilege-check", acl, lambda r: r["result"]["effective"] is False)
        show("筛选日志", "logs", {}, lambda r: r["result"]["lines"] == ["WARNING slow query"],
             cli=["logs", "--contains", "WARNING", "--lines", "10"])
        show("停止练习集群并复核", "stop", {"apply": True}, lambda r: r["result"]["status"]["stopped"] == 3)
        show("停机期间查询 CN", "nodes", {}, lambda r: r["error"]["code"] == "native", code=4)
        show("启动练习集群并复核", "start", {"apply": True}, lambda r: r["result"]["status"]["running"] == 3)
        show("恢复后重新查询节点", "nodes", {}, lambda r: len(r["result"]["nodes"]) == 2)
    finally:
        box.tmp.cleanup()


if __name__ == "__main__":
    main()
