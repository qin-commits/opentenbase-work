"""Inspect heavyweight lock waits for one database on the connected node."""
import json
from datetime import datetime

DESCRIPTION = "查询当前连接节点上目标数据库的重量级锁等待，列出请求模式、阻塞 PID 和可见等待链终点"
ARGUMENTS = ("database",)
MAX_WAITERS = 128


def statement(args):
    # Materialize the limited waiter set before asking the lock manager for individual blockers.
    return f"""WITH activity AS (
        SELECT pid FROM pg_catalog.pg_stat_activity
        WHERE datname = pg_catalog.current_database()
    ), waiting AS (
        SELECT l.pid, pg_catalog.json_agg(pg_catalog.json_build_object(
               'lock_type',l.locktype,'mode',l.mode) ORDER BY l.locktype,l.mode) AS requests
        FROM pg_catalog.pg_locks l JOIN activity a ON a.pid=l.pid
        WHERE NOT l.granted GROUP BY l.pid
    ), sample AS (
        SELECT pid,requests FROM waiting ORDER BY pid LIMIT {MAX_WAITERS}
    ), edges AS (
        SELECT pid,requests,pg_catalog.pg_blocking_pids(pid) AS blockers FROM sample
    )
    SELECT pg_catalog.json_build_object(
        'database',pg_catalog.current_database(),'node',pg_catalog.current_setting('pgxc_node_name'),
        'sampled_at',pg_catalog.to_char(pg_catalog.statement_timestamp() AT TIME ZONE 'UTC',
                                        'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
        'waiter_count',(SELECT count(*) FROM waiting),
        'waiters',COALESCE((SELECT pg_catalog.json_agg(pg_catalog.row_to_json(e) ORDER BY e.pid)
                            FROM edges e),'[]'::json),
        'local_blockers',COALESCE((SELECT pg_catalog.json_agg(a.pid ORDER BY a.pid) FROM activity a
                            WHERE a.pid IN (SELECT pg_catalog.unnest(blockers) FROM edges)),'[]'::json))"""


def pid(value):
    return type(value) is int and 0 < value <= 2147483647


def result(args, output):
    raw = json.loads(output)
    datetime.strptime(raw["sampled_at"], "%Y-%m-%dT%H:%M:%S.%fZ")
    database = args["database"]
    if (raw["database"] != database or not isinstance(raw["node"], str) or not raw["node"]
            or type(raw["waiter_count"]) is not int or raw["waiter_count"] < 0
            or not isinstance(raw["waiters"], list) or len(raw["waiters"]) != min(raw["waiter_count"], MAX_WAITERS)):
        raise ValueError("invalid lock sample")
    waiting = set()
    blockers = set()
    rows = []
    for row in raw["waiters"]:
        waiter = row["pid"]
        requests, ends = row["requests"], row["blockers"]
        if (not pid(waiter) or waiter in waiting or not isinstance(requests, list) or not requests
                or not all(isinstance(r, dict) and set(r) == {"lock_type", "mode"}
                           and all(isinstance(v, str) and v for v in r.values()) for r in requests)
                or not isinstance(ends, list) or not all(type(p) is int and 0 <= p <= 2147483647 for p in ends)):
            raise ValueError("invalid wait data")
        waiting.add(waiter)
        blockers.update(ends)
        rows.append({"pid": waiter, "requests": requests, "blocker_pids": sorted(set(ends))})
    local = raw["local_blockers"]
    if not isinstance(local, list) or not all(pid(p) and p in blockers for p in local):
        raise ValueError("invalid local blockers")
    truncated = raw["waiter_count"] > len(rows)
    return dict(database=database, node=raw["node"], sampled_at=raw["sampled_at"], waiter_count=raw["waiter_count"], truncated=truncated,
                waiters=sorted(rows, key=lambda r: r["pid"]),
                terminal_blocker_pids=None if truncated else sorted(set(local) - waiting),
                other_blocker_pids=sorted(blockers - set(local) - {0}),
                prepared_transaction_blocker=0 in blockers)
