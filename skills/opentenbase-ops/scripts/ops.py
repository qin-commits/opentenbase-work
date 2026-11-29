"""Validated operations shared by argparse and the Agent JSON interface."""
import json
import os
import re
import signal
import shutil
import stat
import subprocess
from collections import Counter
from pathlib import Path

import log_follow
from maintenance_check import maintenance_check
from plugins import CATALOG_PLUGINS
from snapshot_diff import SNAPSHOT_SCHEMA, compare, state_from_counts

VERSION = "1.1.0"
ID = r"^[a-z_][a-z0-9_]{0,62}$"
TYPES = ("integer", "bigint", "text", "boolean", "date", "timestamp")
PRIVILEGES = ("SELECT", "INSERT", "UPDATE", "DELETE")
COLUMN = r"^[a-z_][a-z0-9_]{0,62}:(" + "|".join(TYPES) + ")$"


def identifier(description):
    return {"type": "string", "pattern": ID, "description": description}


FIELDS = {
    "before": dict(SNAPSHOT_SCHEMA, description="基线巡检的 result 对象"),
    "during": dict(SNAPSHOT_SCHEMA, description="维护期间目标应处于停止状态时的 inspect result"),
    "after": dict(SNAPSHOT_SCHEMA, description="后续巡检的 result 对象"),
    "node": {"type": "string", "pattern": r"^(cn|dn|gtm)[0-9]{1,32}$",
             "description": "单个原生节点名，例如 dn0002。省略时操作整个实例"},
    "database": identifier("目标数据库名"),
    "role": {**identifier("已有角色名，role-create 会创建 NOLOGIN 组角色"), "not": {"const": "public"}},
    "schema": dict(identifier("表所属模式"), default="public"),
    "table": identifier("目标表名"),
    "columns": {"type": "array", "items": {"type": "string", "pattern": COLUMN},
                "minItems": 1, "maxItems": 64, "uniqueItems": True, "description": "列名:类型，可重复 --column"},
    "shard_key": identifier("可选的分片键，必须出现在 columns 中"),
    "privilege": {"type": "string", "enum": list(PRIVILEGES), "description": "单项表权限，大写"},
    "apply": {"type": "boolean", "default": False, "description": "执行变更，默认仅预览"},
    "lines": {"type": "integer", "minimum": 1, "maximum": 200, "default": 20,
              "description": "最多返回的匹配行数，1–200"},
    "cursor": {"type": "string", "maxLength": 160, "default": "begin",
               "pattern": "^(?:begin|end|" + log_follow.TOKEN.pattern + ")$",
               "description": "begin 从文件头读取，end 从当前末尾跟踪，续读时原样传回 next_cursor"},
    "contains": {"type": "string", "maxLength": 256, "default": "", "description": "日志字面子串"},
}
TABLE = ("database", "schema", "table")
ACL = TABLE + ("role", "privilege")
OPERATIONS = {
    "status": ("查看整个实例的节点运行统计", ()),
    "nodes": ("从协调节点列出系统目录登记的节点拓扑", ()),
    "compare": ("对比同一实例的两次 inspect 巡检，分别报告控制面和目录变化及可见性", ("before", "after")),
    "maintenance-check": ("用三份巡检核对单节点停止与恢复、其余控制节点及目录登记", ("node", "before", "during", "after")),
    "inspect": ("联合查询控制面与 SQL 目录，按节点名称和端点核对来源及运行状态", ()),
    "db-create": ("创建数据库", ("database",)),
    "table-create": ("创建带指定列的表，可指定分片键", TABLE + ("columns", "shard_key")),
    "role-create": ("创建 NOLOGIN 组角色", ("role",)),
    "grant": ("授予角色一项表权限", ACL),
    "revoke": ("收回角色的一项直接表授权", ACL),
    "privilege-check": ("查询角色对表的有效权限", ACL),
    "log-follow": ("从游标读取配置日志的新完整行，报告轮转、截断和超长行", ("cursor", "lines", "contains")),
    "logs": ("读取指定节点在运维机上可见的日志文件尾部", ("lines", "contains")),
    "start": ("启动整个实例或指定的单个节点", ("node",)),
    "stop": ("停止整个实例或指定的单个节点", ("node",)),
}
for plugin_name, plugin in CATALOG_PLUGINS.items():
    if plugin_name in OPERATIONS or "database" not in plugin.ARGUMENTS:
        raise ValueError(f"目录插件名称重复或未声明目标数据库: {plugin_name}")
    OPERATIONS[plugin_name] = (plugin.DESCRIPTION, plugin.ARGUMENTS)

MUTATIONS = {"db-create", "table-create", "role-create", "grant", "revoke", "start", "stop"}


class Fault(Exception):
    def __init__(self, kind, message, code=3, **details):
        super().__init__(message)
        self.kind = kind
        self.code = code
        self.details = details


def properties(name):
    keys = OPERATIONS[name][1] + (("apply",) if name in MUTATIONS else ())
    fields = {key: FIELDS[key] for key in keys}
    if name == "maintenance-check":
        fields["node"] = dict(fields["node"], description="计划停止并恢复的唯一节点名")
    return fields


def required(name):
    optional = {"shard_key"}
    if name in ("start", "stop"):
        optional.add("node")
    return [key for key, field in properties(name).items() if "default" not in field and key not in optional]


def argument_schema(name):
    return {"type": "object", "properties": properties(name),
            "additionalProperties": False, "required": required(name)}


def error_reply(name, exc):
    error = {"code": exc.kind, "message": str(exc)}
    if exc.details:
        error["details"] = exc.details
    return {"ok": False, "operation": name, "error": error}


def call_operation(name, args):
    try:
        return {"ok": True, "operation": name, "result": execute(name, args)}, 0
    except Fault as exc:
        return error_reply(name, exc), exc.code


def validate(name, args):
    fields = properties(name)
    if not isinstance(args, dict):
        raise Fault("input", "arguments 需要 JSON 对象", 2)
    unknown = sorted(args.keys() - fields.keys())
    missing = sorted(set(required(name)) - args.keys())
    if missing or unknown:
        raise Fault("input", "参数缺失或包含未知字段，请查看 schema", 2, missing=missing, unknown=unknown)
    values = {key: field["default"] for key, field in fields.items() if "default" in field}
    values.update(args)
    for key, value in values.items():
        f = fields[key]
        typ = {"string": str, "integer": int, "array": list, "boolean": bool, "object": dict}[f["type"]]
        valid = type(value) is typ
        if valid and typ is str:
            valid = (len(value) <= f.get("maxLength", 256) and
                     ("pattern" not in f or re.fullmatch(f["pattern"], value)) and
                     ("enum" not in f or value in f["enum"]))
        elif valid and typ is int:
            valid = f["minimum"] <= value <= f["maximum"]
        elif valid and typ is list:
            valid = (f["minItems"] <= len(value) <= f["maxItems"] and
                     all(isinstance(col, str) and re.fullmatch(COLUMN, col) for col in value))
        if not valid:
            raise Fault("input", "无效参数 " + key, 2, field=key)
    if "columns" in values:
        names = [c.split(":")[0] for c in values["columns"]]
        if len(names) != len(set(names)) or ("shard_key" in values and values["shard_key"] not in names):
            raise Fault("input", "列名必须唯一，分布键必须对应已定义列", 2)
    if values.get("role") == "public":
        raise Fault("input", "请指定具体角色，public 代表所有角色", 2)
    return values


def setting(key):
    value = os.environ.get(key)
    if not value:
        raise Fault("config", "请配置 " + key)
    return value


def native(argv, *, check_acl=False, read_only=False, script=None, cwd=None):
    try:
        timeout = int(os.environ.get("OTB_TIMEOUT", "60"))
        if timeout < 1 or timeout > 3600:
            raise ValueError
    except ValueError:
        raise Fault("config", "OTB_TIMEOUT 应为 1–3600 秒")
    env = dict(os.environ, PGCLIENTENCODING="UTF8")
    if read_only:
        env["PGOPTIONS"] = (env.get("PGOPTIONS", "") + " -c default_transaction_read_only=on").strip()
    if check_acl:
        # GRANT/REVOKE can succeed at the process level while issuing only a server WARNING.
        env["PGOPTIONS"] = (env.get("PGOPTIONS", "") + " -c client_min_messages=warning").strip()
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.PIPE if script is not None else subprocess.DEVNULL,
                                stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, start_new_session=True,
                                env=env, cwd=cwd)
    except OSError as exc:
        raise Fault("config", f"无法运行 {Path(argv[0]).name} (errno {exc.errno})")
    with proc:
        try:
            output, errors = proc.communicate(input=script.encode("utf-8") if script is not None else None, timeout=timeout)
        except (subprocess.TimeoutExpired, KeyboardInterrupt) as exc:
            # Helpers can outlive their parent and still hold a pipe open.
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            if isinstance(exc, KeyboardInterrupt):
                raise
            raise Fault("timeout", "原生命令超时，变更可能已生效，请先核实实际状态", 4,
                        timeout_seconds=timeout)
    # OpenTenBase V5.21 emits "(42P04) message". Other psql builds use "42P04: message".
    states = [a or b for a, b in re.findall(
        rb"^(?:psql:<stdin>:[0-9]+:[ \t]*)?[^:\r\n]+:[ \t]+(?:\(([0-9A-Z]{5})\)|([0-9A-Z]{5}):)", errors, re.MULTILINE)]
    if check_acl and proc.returncode == 0:
        warning = next((code for code in states if code in (b"01006", b"01007")), None)
        if warning:
            raise Fault("privilege", "数据库报告本次权限变更未完全生效", 4,
                        native_exit=0, sqlstate=warning.decode())
    if proc.returncode:
        reason = next((code for code in states if code[:2] not in (b"00", b"01", b"02")), None)
        details = {"native_exit": proc.returncode}
        message = f"{Path(argv[0]).name} 退出码 {proc.returncode}"
        if reason:
            details["sqlstate"] = reason.decode()
            message += " SQLSTATE=" + details["sqlstate"]
        raise Fault("native", message, 4, **details)
    return output.decode("utf-8", "replace")


def controller_workdir():
    # V5.21 writes ./logs even during status. Create it before starting concurrent controllers.
    def prepare(directory):
        logs = directory / "logs"
        logs.mkdir(mode=0o700, exist_ok=True, parents=True)
        if not os.access(logs, os.W_OK | os.X_OK):
            raise PermissionError("control log directory")
        return directory

    try:
        override = os.environ.get("OTB_CTL_WORKDIR")
        if override:
            return prepare(Path(override).expanduser())
        try:
            return prepare(Path.cwd())
        except OSError:
            xdg = os.environ.get("XDG_STATE_HOME")
            state = Path(xdg) if xdg and Path(xdg).is_absolute() else Path.home() / ".local/state"
            return prepare(state / "opentenbase-ops")
    except (OSError, RuntimeError) as exc:
        raise Fault("config", f"无法准备原生控制日志目录，请设置可写的 OTB_CTL_WORKDIR ({type(exc).__name__})")


def ctl(action, node=None):
    try:
        config = Path(setting("OTB_CTL_CONFIG")).expanduser().resolve(strict=True)
        if not config.is_file():
            raise Fault("config", "OTB_CTL_CONFIG 应指向普通配置文件")
    except (OSError, RuntimeError) as exc:
        raise Fault("config", f"无法定位 OTB_CTL_CONFIG ({type(exc).__name__})")
    command = os.environ.get("OTB_CTL", "opentenbase_ctl")
    executable = shutil.which(command)
    if not executable:
        raise Fault("config", f"找不到可执行的控制工具 {Path(command).name}")
    argv = [os.path.abspath(executable), action, "-c", str(config)]
    if node is not None:
        argv.extend(["-n", node])
    return native(argv, cwd=controller_workdir())


def counters(output, labels):
    fields = (label + r":[ \t]*([0-9]{1,10})" for label in labels)
    pattern = r"^[ \t]*\[Result\][ \t]*" + r",[ \t]*".join(fields) + r"[ \t]*\r?$"
    matches = re.findall(pattern, output, re.MULTILINE)
    if len(matches) != 1:
        raise Fault("protocol", "控制工具未返回可识别的唯一 [Result] 汇总", 4)
    nums = tuple(map(int, matches[0]))
    if sum(nums[1:]) != nums[0]:
        raise Fault("protocol", "控制工具返回的节点计数不一致", 4)
    return dict(zip((label.lower() for label in labels), nums))


def status():
    output = ctl("status")
    data = counters(output, ("Total", "Running", "Stopped", "Unknown"))
    result = dict(state=state_from_counts(data), **data)
    for field, label in (("instance", "Instance name"), ("version", "Version")):
        match = re.search(r"^" + label + r":[ \t]*([^\s]+)[ \t]*$", output, re.MULTILINE)
        if match:
            result[field] = match[1]
    rows = re.findall(r"^[ \t]*Node ([^()\s]+)\(([^()\s]+)\) is (Running|Stopped|Unknown)[ \t]*$",
                      output, re.MULTILINE)
    # Concurrent native writers can interleave lines. Publish only reconciled detail.
    identities = {(name, endpoint) for name, endpoint, _ in rows}
    if rows and len(rows) == len(identities) == data["total"] and all(
            sum(row[2].lower() == key for row in rows) == data[key]
            for key in ("running", "stopped", "unknown")):
        result["nodes"] = [{"name": name, "endpoint": endpoint, "state": node_state.lower()}
                           for name, endpoint, node_state in sorted(rows)]
    return result


def inspect_cluster():
    # Keep independent evidence when either the controller or the coordinator is down.
    control, _ = call_operation("status", {})
    catalog, _ = call_operation("nodes", {})
    sources = {"control": {"ok": control["ok"]}, "catalog": {"ok": catalog["ok"]}}
    entries = {}
    if control["ok"]:
        snapshot = control["result"]
        sources["control"].update({k: v for k, v in snapshot.items() if k != "nodes"})
        sources["control"]["details_available"] = "nodes" in snapshot
        for row in snapshot.get("nodes", []):
            key = row["name"], row["endpoint"]
            entries[key] = dict(row, type=None, sources=["control"])
    else:
        sources["control"]["error"] = control["error"]

    catalog_rows = []
    if catalog["ok"]:
        rows = catalog["result"]["nodes"]
        sources["catalog"]["count"] = len(rows)
        # Keep repeated catalog identities distinct. Only attach a state to a unique match.
        counts = Counter((r["node_name"], f'{r["node_host"]}:{r["node_port"]}') for r in rows)
        for row in rows:
            name, endpoint = row["node_name"], f'{row["node_host"]}:{row["node_port"]}'
            key = name, endpoint
            if key in entries and counts[key] == 1:
                entries[key].update(type=row["node_type"], sources=["control", "catalog"])
            else:
                catalog_rows.append(dict(name=name, endpoint=endpoint, type=row["node_type"],
                                         state=None, sources=["catalog"]))
    else:
        sources["catalog"]["error"] = catalog["error"]

    if not (control["ok"] or catalog["ok"]):
        raise Fault("unavailable", "控制面与 SQL 目录均未取得结果", 4, sources=sources)
    nodes = sorted([*entries.values(), *catalog_rows],
                   key=lambda r: (r["name"], r["endpoint"], r["type"] or ""))
    return {"sources": sources, "nodes": nodes}


def lifecycle(action, node=None):
    expected = "running" if action == "start" else "stopped"
    target = {}
    if node is not None:
        try:
            before = status()
        except Fault as exc:
            exc.details.update(phase="select", scope="node", node=node)
            raise
        rows = before.get("nodes", [])
        matches = [row for row in rows if row["name"] == node]
        if len(matches) != 1:
            raise Fault("precondition", "完整控制面明细中需要恰好一个同名节点", 4,
                        node=node, scope="node", phase="select", status=before)
        target = dict(scope="node", node=node, endpoint=matches[0]["endpoint"])
        if matches[0]["state"] == expected:
            return dict(mode="unchanged", status=before, **target)
        expected_nodes = {(r["name"], r["endpoint"]): r["state"] for r in rows}
        expected_nodes[(node, target["endpoint"])] = expected

    try:
        progress = counters(ctl(action, node), ("Total", "Success", "Failed"))
    except Fault as exc:
        if target:
            exc.details.update(phase="apply", **target)
        raise
    if progress["failed"]:
        raise Fault("partial", f'{action} 报告 {progress["failed"]}/{progress["total"]} 个节点失败，请查询 status',
                    4, native=progress, **target)
    try:
        observed = status()
    except Fault as exc:
        exc.details.update(phase="verify", native=progress, **target)
        raise
    if node is None:
        confirmed = observed["state"] == expected and observed["total"] == progress["total"]
    else:
        actual = {(r["name"], r["endpoint"]): r["state"] for r in observed.get("nodes", [])}
        confirmed = progress["total"] == 1 and actual == expected_nodes
    if not confirmed:
        raise Fault("postcondition", f'{action} 后的节点状态或数量与预期不符，请查询 status', 4,
                    native=progress, status=observed, **target)
    return dict(mode="applied", native=progress, status=observed, **target)


def logs(a, *, follow=False):
    path = Path(setting("OTB_LOG_FILE"))
    window = 1024 * 1024
    try:
        # Non-blocking open also avoids hanging if a rotated path becomes a FIFO.
        with open(path, "rb", opener=lambda name, flags: os.open(name, flags | os.O_NONBLOCK)) as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise Fault("config", "OTB_LOG_FILE 应指向普通文件")
            if follow:
                try:
                    return log_follow.poll(stream, path, info, a)
                except ValueError as exc:
                    raise Fault("input", str(exc), 2) from exc
            floor = max(0, info.st_size - window)
            right = info.st_size
            carry = b""
            matched = []
            while right > floor and len(matched) < a["lines"]:
                left = max(floor, right - max(8192, len(carry)))
                stream.seek(left)
                block = stream.read(right - left) + carry
                if left > floor:
                    # Keep the boundary line together, including split UTF-8 characters.
                    cut = block.find(b"\n") + 1
                    if cut == 0:
                        carry, right = block, left
                        continue
                    carry, block = block[:cut], block[cut:]
                elif floor:
                    stream.seek(floor - 1)
                    if stream.read(1) != b"\n":
                        _, _, block = block.partition(b"\n")
                for line in reversed(block.decode("utf-8", "replace").splitlines()):
                    if a["contains"] in line:
                        matched.append(line)
                        if len(matched) == a["lines"]:
                            break
                right = left
    except OSError as exc:
        raise Fault("config", f"无法读取 OTB_LOG_FILE (errno {exc.errno})")
    return {"lines": matched[::-1], "window_truncated": bool(floor)}


def quote(name):
    # Identifiers are already validated against ID.
    return '"' + name + '"'


def statement(name, a):
    if name == "nodes":
        return ("SELECT COALESCE(json_agg(row_to_json(n) ORDER BY n.node_name), '[]'::json) "
                "FROM (SELECT node_name, node_type, node_host, node_port FROM pg_catalog.pgxc_node) n")
    if name == "db-create":
        return "CREATE DATABASE " + quote(a["database"])
    if name == "role-create":
        return "CREATE ROLE " + quote(a["role"]) + " NOLOGIN"
    if name in CATALOG_PLUGINS:
        return CATALOG_PLUGINS[name].statement(a)
    table = quote(a["schema"]) + "." + quote(a["table"])
    if name == "table-create":
        cols = [c.split(":") for c in a["columns"]]
        stmt = "CREATE TABLE " + table + " (" + ", ".join(quote(col) + " " + typ for col, typ in cols) + ")"
        if "shard_key" in a:
            stmt += " DISTRIBUTE BY SHARD (" + quote(a["shard_key"]) + ")"
        return stmt
    if name == "privilege-check":
        return f"SELECT pg_catalog.has_table_privilege('{a['role']}', '{table}', '{a['privilege']}')"
    if name not in ("grant", "revoke"):
        raise Fault("protocol", "该操作缺少固定 SQL 实现", 4)
    verb, prep = ("GRANT", "TO") if name == "grant" else ("REVOKE", "FROM")
    return f"{verb} {a['privilege']} ON TABLE {table} {prep} " + quote(a["role"])


def execute(name, args):
    a = validate(name, args)
    if name in ("logs", "log-follow"):
        return logs(a, follow=name == "log-follow")
    if name == "status":
        return status()
    if name == "inspect":
        return inspect_cluster()
    if name in ("compare", "maintenance-check"):
        try:
            if name == "maintenance-check":
                return maintenance_check(**a)
            return compare(**a)
        except ValueError as exc:
            raise Fault("input", str(exc), 2)
    if name in ("start", "stop"):
        node = a.get("node")
        if not a["apply"]:
            command = ["opentenbase_ctl", name, "-c", "<OTB_CTL_CONFIG>"]
            if node is not None:
                return dict(mode="preview", scope="node", node=node, command=command + ["-n", node])
            return dict(mode="preview", scope="whole-instance", command=command)
        return lifecycle(name, node)
    sql = statement(name, a)
    db = ("postgres" if name in ("nodes", "db-create", "role-create") else a["database"])
    if name in MUTATIONS and not a["apply"]:
        return {"mode": "preview", "database": db, "sql": sql}
    argv = [os.environ.get("OTB_PSQL", "psql"), "-X", "-w", "-qAt",
            "-v", "ON_ERROR_STOP=1", "-v", "VERBOSITY=verbose",
            "-h", setting("PGHOST"), "-p", setting("PGPORT"), "-U", setting("PGUSER"),
            "-d", db]
    script = sql if getattr(CATALOG_PLUGINS.get(name), "PSQL_SCRIPT", False) else None
    argv.extend(["-f", "-"] if script is not None else ["-c", sql])
    output = native(argv, check_acl=name in ("grant", "revoke"), read_only=name not in MUTATIONS, script=script).strip()
    if name in CATALOG_PLUGINS:
        try:
            return CATALOG_PLUGINS[name].result(a, output)
        except (TypeError, KeyError, ValueError, RecursionError):
            raise Fault("protocol", "psql 返回的目录结构不符合预期", 4)
    if name == "nodes":
        try:
            nodes = json.loads(output)
            if not isinstance(nodes, list) or not all(isinstance(n, dict) and
                    all(isinstance(n.get(k), str) for k in ("node_name", "node_host", "node_type")) and
                    type(n.get("node_port")) is int for n in nodes):
                raise ValueError
        except (ValueError, RecursionError):
            raise Fault("protocol", "psql 返回的节点目录结构不符合预期", 4)
        return {"nodes": nodes}
    if name == "privilege-check":
        if output not in ("t", "f"):
            raise Fault("protocol", "psql 未返回权限布尔值", 4)
        return {"effective": output == "t"}
    return {"mode": "applied", "database": db}
