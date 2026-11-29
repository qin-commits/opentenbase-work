#!/usr/bin/env python3
"""Test double for two process boundaries. Invoked only from a temporary sandbox."""
import json
import os
import re
import sys
from pathlib import Path

case = Path(os.environ["OTB_FIXTURE_DIR"])
state_path = case / "state.json"
original = state_path.read_text()
state = json.loads(original)
ENDPOINTS = {"cn01": "cn.fixture.invalid:11000", "dn01": "dn.fixture.invalid:11001",
             "gtm01": "gtm.fixture.invalid:10999"}
args = sys.argv[1:]
tool = Path(sys.argv[0]).name
with (case / "calls.jsonl").open("a") as dest:
    print(json.dumps([tool] + args), file=dest)


def fail(message):
    print(message, file=sys.stderr)
    sys.exit(1)


def save():
    if state != json.loads(original):
        pending = state_path.with_suffix(f".{os.getpid()}.tmp")
        pending.write_text(json.dumps(state))
        pending.replace(state_path)


def control():
    if args[1:3] != ["-c", str(case / "cluster.ini")]:
        fail("unexpected config")
    stopped = set(state.get("stopped_nodes", [] if state["online"] else ENDPOINTS))
    if args == ["status", "-c", str(case / "cluster.ini")]:
        print("Instance name: course_fixture")
        for name, endpoint in ENDPOINTS.items():
            print(f"Node {name}({endpoint}) is {'Stopped' if name in stopped else 'Running'}")
        print(f"[Result] Total: 3, Running: {3-len(stopped)}, Stopped: {len(stopped)}, Unknown: 0")
        return
    if args[0] not in ("start", "stop"):
        fail("unexpected control action")
    if len(args) == 3:
        targets = set(ENDPOINTS)
    elif len(args) == 5 and args[3] == "-n" and args[4] in ENDPOINTS:
        targets = {args[4]}
    else:
        fail("unexpected selector")
    stopped = stopped | targets if args[0] == "stop" else stopped - targets
    state.update(online="cn01" not in stopped, stopped_nodes=sorted(stopped))
    save()
    print(f"[Result] Total: {len(targets)}, Success: {len(targets)}, Failed: 0")


def sql():
    expected = ["-X", "-w", "-qAt", "-v", "ON_ERROR_STOP=1", "-v", "VERBOSITY=verbose",
                "-h", "cn.fixture.invalid", "-p", "11000", "-U", "course", "-d"]
    if args[:len(expected)] != expected or args[-2] not in ("-c", "-f"):
        fail("unexpected psql options")
    db, query = args[-3], args[-1]
    if not state["online"] or db not in state["databases"]:
        fail("FATAL:  08006: unavailable")
    tables = state["databases"][db]
    if args[-2] == "-f":
        script = sys.stdin.read()
        match = re.search(r'LOCK TABLE ONLY ("\w+"\."\w+") IN ACCESS SHARE MODE', script)
        if query != "-" or not match or "default_transaction_read_only=on" not in os.environ.get("PGOPTIONS", ""):
            fail("invalid read-only placement script")
        table = match[1]
        if table not in tables:
            fail("psql:<stdin>:2: ERROR:  (42P01) missing table")
        role = re.search(r"(?:^| )role=(\w+)", os.environ.get("PGOPTIONS", ""))
        if role and [db, table, role[1], "SELECT"] not in state["acl"]:
            fail("psql:<stdin>:2: ERROR:  (42501) permission denied")
        info = state["catalog"][db][table]
        print(json.dumps({"kind": "r", "locator": info["locator"], "members": [{"id": 1, "name": "dn01"}]}))
        if info["locator"] == "S" and table == '"public"."events"' and db in state.get("probe_rows", {}):
            print("1|16")
        print("OTB_PLACEMENT_END")
        return
    if "pg_catalog.pg_blocking_pids(" in query:
        if "default_transaction_read_only=on" not in os.environ.get("PGOPTIONS", ""):
            fail("lock sample requires a read-only transaction")
        print(json.dumps(dict(database=db, node="cn01", sampled_at="2026-11-27T00:00:00.000000Z", waiter_count=0, waiters=[], local_blockers=[])))
        return
    if "pg_catalog.aclexplode(" in query:
        if "default_transaction_read_only=on" not in os.environ.get("PGOPTIONS", ""):
            fail("ACL evidence requires a read-only query")
        role = re.search(r"r.rolname='(\w+)'", query)[1]
        schema = re.search(r"n.nspname='(\w+)'", query)[1]
        name = re.search(r"c.relname='(\w+)'", query)[1]
        privilege = re.search(r"acl.privilege_type='(\w+)'", query)[1]
        table = f'"{schema}"."{name}"'
        owner = role == "course"
        role_exists = owner or role in state["roles"]
        if not role_exists or table not in tables:
            print(json.dumps(dict(status="not_found", role_exists=role_exists, relation_exists=table in tables)))
            return
        direct = owner or [db, table, role, privilege] in state["acl"]
        entries = [dict(via="direct", grantee=role, grantor="course", grantable=False)] if direct else []
        explicit = state["catalog"][db][table].get("acl_explicit", False)
        print(json.dumps(dict(status="explained", relation_kind="r", effective=direct, grant_option=owner,
                              schema_usage=True, superuser=owner, owner="course", ownership="direct" if owner else None,
                              acl_origin="explicit" if explicit else "default", entries=entries)))
        return
    if "LEFT JOIN pg_catalog.pgxc_class" in query:
        scope = re.search(r"n.nspname = '(\w+)' AND c.relname = '(\w+)'", query)
        if not scope:
            fail("missing table scope")
        name = f'"{scope[1]}"."{scope[2]}"'
        print(json.dumps(state.get("catalog", {}).get(db, {}).get(name)))
    elif query.startswith("SELECT COALESCE") and "FROM pg_catalog.pgxc_node" in query:
        print(json.dumps([{"node_name": n, "node_type": n[0].upper(), "node_host": host, "node_port": port}
                          for n, host, port in [("cn01", "cn.fixture.invalid", 11000),
                                                ("dn01", "dn.fixture.invalid", 11001)]]))
    elif m := re.fullmatch(r'CREATE DATABASE "(\w+)"', query):
        if m[1] in state["databases"]:
            fail("ERROR:  (42P04) existing database")
        state["databases"][m[1]] = []
    elif m := re.fullmatch(r'CREATE ROLE "(\w+)" NOLOGIN', query):
        if m[1] in state["roles"]:
            fail("ERROR:  42710: existing role")
        state["roles"].append(m[1])
    elif query == "SELECT current_user":
        print(os.environ.get("PGOPTIONS", "").split("role=")[-1])
    elif query == "SELECT pclocatortype FROM pg_catalog.pgxc_class WHERE pcrelid = 'public.events'::regclass":
        if '"public"."events"' not in tables:
            fail("missing events table")
        print("S")
    elif query.startswith("INSERT INTO public.events VALUES "):
        state.setdefault("probe_rows", {})[db] = "course_probe"
    elif m := re.fullmatch(r"SELECT xc_node_id, message FROM public.events WHERE id = ([0-9]+)", query):
        if db in state.get("probe_rows", {}) and 1 <= int(m[1]) <= 16:
            print("1|course_probe")
    elif query == "SELECT xc_node_id, count(*) FROM public.events GROUP BY xc_node_id ORDER BY xc_node_id":
        if db in state.get("probe_rows", {}):
            print("1|16")
    elif re.fullmatch(r'CLEAN CONNECTION TO ALL FOR DATABASE "otb_course_[0-9a-f]+"', query):
        pass
    elif m := re.fullmatch(r'DROP DATABASE "(otb_course_[0-9a-f]+)"', query):
        del state["databases"][m[1]]
        state.get("probe_rows", {}).pop(m[1], None)
        state.get("catalog", {}).pop(m[1], None)
        state["acl"] = [acl for acl in state["acl"] if acl[0] != m[1]]
    elif m := re.fullmatch(r'DROP ROLE "(otb_(?:reader|recipient)_[0-9a-f]+)"', query):
        state["roles"].remove(m[1])
    elif m := re.fullmatch(r'CREATE TABLE ("\w+"\."\w+") \(.+?\)(?: DISTRIBUTE BY SHARD \("\w+"\))?', query):
        if m[1] in tables:
            fail("ERROR:  42P07: existing table")
        tables.append(m[1])
        columns = [{"name": col, "type": typ, "not_null": False}
                   for col, typ in re.findall(r'"(\w+)" (bigint|integer|text|boolean|date|timestamp)', query)]
        key = re.search(r'DISTRIBUTE BY SHARD \("(\w+)"\)', query)
        state.setdefault("catalog", {}).setdefault(db, {})[m[1]] = {
            "columns": columns, "locator": "S" if key else None, "keys": [key[1]] if key else []}
    elif m := re.fullmatch(r'(GRANT|REVOKE) (\w+) ON TABLE ("\w+"\."\w+") (TO|FROM) "(\w+)"', query):
        if m[3] not in tables or m[5] not in state["roles"]:
            fail("missing object")
        if "role=" in os.environ.get("PGOPTIONS", "") and m[1] == "GRANT":
            print("WARNING:  (01007) no privileges were granted", file=sys.stderr)
            sys.exit(0)
        state["catalog"][db][m[3]]["acl_explicit"] = True
        acl = [db, m[3], m[5], m[2]]
        if (m[1], m[4]) == ("GRANT", "TO") and acl not in state["acl"]:
            state["acl"].append(acl)
        elif (m[1], m[4]) == ("REVOKE", "FROM") and acl in state["acl"]:
            state["acl"].remove(acl)
    elif m := re.fullmatch(r"""SELECT pg_catalog.has_table_privilege\('(\w+)', '("\w+"\."\w+")', '(\w+)'\)""", query):
        if m[2] not in tables or m[1] not in state["roles"]:
            fail("missing object")
        print("t" if [db, m[2], m[1], m[3]] in state["acl"] else "f")
    else:
        fail("unsupported fixture SQL")
    save()


if "FIXTURE_STDOUT" in os.environ:
    print(os.environ["FIXTURE_STDOUT"])
elif tool == "opentenbase_ctl":
    control()
elif tool == "psql":
    sql()
else:
    fail("unexpected executable")
