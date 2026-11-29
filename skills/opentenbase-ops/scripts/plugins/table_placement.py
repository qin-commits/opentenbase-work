"""Count visible rows per data node for an ordinary SHARD table on OpenTenBase 5.x."""
import json
import re

DESCRIPTION = "精确统计普通 SHARD 表在各 DN 上的可见行数和占比（全表扫描），并列出零行承载节点"
ARGUMENTS = ("database", "schema", "table")
PSQL_SCRIPT = True


def statement(a):
    # Identifiers pass the shared CLI validator before interpolation. Lock the same
    # relation used for metadata and counts throughout one read-only CN transaction.
    table = f'"{a["schema"]}"."{a["table"]}"'
    return rf"""BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
LOCK TABLE ONLY {table} IN ACCESS SHARE MODE;
SELECT pg_catalog.json_build_object(
    'kind', c.relkind, 'locator', x.pclocatortype,
    'members', COALESCE((
        SELECT pg_catalog.json_agg(pg_catalog.json_build_object('id', n.node_id, 'name', n.node_name))
        FROM pg_catalog.pgxc_node n WHERE n.node_type = 'D'
        AND (n.oid = ANY(x.nodeoids) OR n.oid = ANY(x.coldnodeoids))
    ), '[]'::json)) AS placement_meta,
    COALESCE(c.relkind = 'r' AND x.pclocatortype = 'S', false) AS placement_count
FROM pg_catalog.pg_class c
LEFT JOIN pg_catalog.pgxc_class x ON x.pcrelid = c.oid
WHERE c.oid = '{table}'::pg_catalog.regclass
\gset
\echo :placement_meta
\if :placement_count
SELECT xc_node_id, count(*) FROM ONLY {table} GROUP BY xc_node_id ORDER BY xc_node_id;
\endif
COMMIT;
\echo OTB_PLACEMENT_END
"""


def result(a, output):
    lines = output.splitlines()
    if len(lines) < 2 or lines[-1] != "OTB_PLACEMENT_END":
        raise ValueError("missing transaction result")
    meta = json.loads(lines[0])
    kind, locator, members = meta["kind"], meta["locator"], meta["members"]
    if not isinstance(kind, str) or len(kind) != 1 or (
            locator is not None and (not isinstance(locator, str) or len(locator) != 1)):
        raise ValueError("invalid relation metadata")
    if not isinstance(members, list):
        raise ValueError("invalid table membership")
    names = {}
    for member in members:
        ident, name = member["id"], member["name"]
        if (type(ident) is not int or not -(2**31) <= ident < 2**31 or ident in names
                or not isinstance(name, str) or not name):
            raise ValueError("invalid member")
        names[ident] = name

    target = {k: a[k] for k in ARGUMENTS}
    target.update(relation_kind=kind, locator=locator)
    if kind != "r" or locator != "S":
        if len(lines) != 2:
            raise ValueError("unexpected counts for unsupported relation")
        return dict(target, status="unsupported")

    counts = {}
    for line in lines[1:-1]:
        if not re.fullmatch(r"-?[0-9]{1,10}\|[1-9][0-9]{0,18}", line):
            raise ValueError("invalid grouped count")
        ident, count = map(int, line.split("|"))
        if ident in counts or not -(2**31) <= ident < 2**31 or count >= 2**63:
            raise ValueError("invalid node identifier or count")
        counts[ident] = count

    total = sum(counts.values())
    nodes = []
    for ident in sorted(names.keys() | counts.keys()):
        count = counts.get(ident, 0)
        nodes.append(dict(node_id=ident, name=names.get(ident), rows=count,
                          share_pct=round(count * 100 / total, 2) if total else None))
    return dict(target, status="counted", total_rows=total, catalog_members=len(names),
                nodes_with_rows=len(counts), unmapped_node_ids=sorted(counts.keys() - names.keys()),
                nodes=nodes)
