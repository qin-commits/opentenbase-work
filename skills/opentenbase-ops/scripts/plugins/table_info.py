"""Read column and distribution metadata from the coordinator's catalogs."""
import json

DESCRIPTION = "核对数据库中的列类型、非空约束、分布策略及有序分布键"
ARGUMENTS = ("database", "schema", "table")


def statement(a):
    # One CN catalog snapshot, also when the table has no visible columns.
    return f"""SELECT COALESCE((
        SELECT pg_catalog.json_build_object(
            'locator', x.pclocatortype,
            'columns', COALESCE((
                SELECT pg_catalog.json_agg(pg_catalog.json_build_object(
                    'name', a.attname, 'type', pg_catalog.format_type(a.atttypid, a.atttypmod),
                    'not_null', a.attnotnull) ORDER BY a.attnum)
                FROM pg_catalog.pg_attribute a
                WHERE a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
            ), '[]'::json),
            'keys', COALESCE((
                SELECT pg_catalog.json_agg(a.attname ORDER BY k.pos)
                FROM pg_catalog.unnest(x.discolnums::smallint[]) WITH ORDINALITY AS k(num, pos)
                JOIN pg_catalog.pg_attribute a ON a.attrelid = c.oid AND a.attnum = k.num
            ), '[]'::json))
        FROM pg_catalog.pg_class c
        JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
        LEFT JOIN pg_catalog.pgxc_class x ON x.pcrelid = c.oid
        WHERE n.nspname = '{a["schema"]}' AND c.relname = '{a["table"]}' AND c.relkind IN ('r','p','f')
    ), 'null'::json)"""


def result(a, output):
    target = {key: a[key] for key in ARGUMENTS}
    info = json.loads(output)
    if info is None:
        return dict(target, exists=False)
    columns, keys, locator = info["columns"], info["keys"], info["locator"]
    if not isinstance(columns, list) or not all(isinstance(c, dict)
            and isinstance(c.get("name"), str) and isinstance(c.get("type"), str)
            and type(c.get("not_null")) is bool for c in columns):
        raise ValueError
    if (locator is not None and not isinstance(locator, str)) or not isinstance(keys, list):
        raise ValueError
    names = {c["name"] for c in columns}
    if not all(isinstance(key, str) and key in names for key in keys):
        raise ValueError
    return dict(target, exists=True, columns=columns, distribution={"code": locator, "keys": keys})
