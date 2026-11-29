"""Explain one table privilege for one role using a single coordinator catalog snapshot."""
import json

DESCRIPTION = "核对角色的一项表权限、转授权和模式 USAGE，并区分直接授权、角色继承、PUBLIC 与未继承的成员授权"
ARGUMENTS = ("database", "schema", "table", "role", "privilege")
TABLE_KINDS = ("r", "p", "v", "m", "f")
VIA = ("direct", "inherited", "public", "membership_only")


def statement(a):
    # All interpolated names and the privilege are validated in ops.validate.
    priv = a["privilege"]
    return f"""SELECT CASE WHEN c.oid IS NULL OR r.oid IS NULL THEN
    pg_catalog.json_build_object('status','not_found','role_exists',r.oid IS NOT NULL,'relation_exists',c.oid IS NOT NULL)
    WHEN c.relkind IN ('r','p','v','m','f') THEN
    pg_catalog.json_build_object('status','explained', 'relation_kind',c.relkind,
        'effective',pg_catalog.has_table_privilege(r.oid,c.oid,'{priv}'),
        'grant_option',pg_catalog.has_table_privilege(r.oid,c.oid,'{priv} WITH GRANT OPTION'),
        'schema_usage',pg_catalog.has_schema_privilege(r.oid,c.relnamespace,'USAGE'),
        'superuser',r.rolsuper, 'owner',pg_catalog.pg_get_userbyid(c.relowner),
        'ownership',CASE WHEN r.oid=c.relowner THEN 'direct'
                         WHEN NOT r.rolsuper AND pg_catalog.pg_has_role(r.oid,c.relowner,'USAGE') THEN 'inherited' END,
        'acl_origin',CASE WHEN c.relacl IS NULL THEN 'default' ELSE 'explicit' END,
        'entries',COALESCE((
            SELECT pg_catalog.json_agg(pg_catalog.row_to_json(e) ORDER BY e.via,e.grantee,e.grantor)
            FROM (
                SELECT CASE WHEN acl.grantee=0 THEN 'public'
                            WHEN acl.grantee=r.oid THEN 'direct'
                            WHEN r.rolsuper THEN NULL
                            WHEN pg_catalog.pg_has_role(r.oid,acl.grantee,'USAGE') THEN 'inherited'
                            WHEN pg_catalog.pg_has_role(r.oid,acl.grantee,'MEMBER') THEN 'membership_only'
                       END AS via,
                       CASE WHEN acl.grantee=0 THEN 'PUBLIC' ELSE pg_catalog.pg_get_userbyid(acl.grantee) END AS grantee,
                       pg_catalog.pg_get_userbyid(acl.grantor) AS grantor, acl.is_grantable AS grantable
                FROM pg_catalog.aclexplode(COALESCE(c.relacl,pg_catalog.acldefault('r',c.relowner))) acl
                WHERE acl.privilege_type='{priv}'
            ) e WHERE e.via IS NOT NULL
        ),'[]'::json))
    ELSE pg_catalog.json_build_object('status','unsupported','relation_kind',c.relkind) END
FROM (VALUES (1)) AS probe(dummy)
LEFT JOIN pg_catalog.pg_roles r ON r.rolname='{a["role"]}'
LEFT JOIN pg_catalog.pg_namespace n ON n.nspname='{a["schema"]}'
LEFT JOIN pg_catalog.pg_class c ON c.relnamespace=n.oid AND c.relname='{a["table"]}'"""


def result(a, output):
    data = json.loads(output)
    target = {k: a[k] for k in ARGUMENTS}
    if data["status"] == "not_found":
        if (set(data) != {"status", "role_exists", "relation_exists"}
                or any(type(data[k]) is not bool for k in ("role_exists", "relation_exists"))
                or data["role_exists"] and data["relation_exists"]):
            raise ValueError("invalid lookup result")
        return dict(target, **data)
    kind = data["relation_kind"]
    if not isinstance(kind, str) or len(kind) != 1:
        raise ValueError("invalid relation kind")
    if kind not in TABLE_KINDS:
        if data != {"status": "unsupported", "relation_kind": kind}:
            raise ValueError("unexpected evidence for unsupported relation")
        return dict(target, **data)
    fields = {"status", "relation_kind", "effective", "grant_option", "schema_usage", "superuser",
              "owner", "ownership", "acl_origin", "entries"}
    if (set(data) != fields or data["status"] != "explained" or data["ownership"] not in ("direct", "inherited", None)
            or data["acl_origin"] not in ("default", "explicit")
            or not isinstance(data["owner"], str) or not data["owner"]
            or any(type(data[k]) is not bool for k in ("effective", "grant_option", "schema_usage", "superuser"))
            or not isinstance(data["entries"], list)):
        raise ValueError("invalid privilege evidence")
    for entry in data["entries"]:
        if (not isinstance(entry, dict) or entry["via"] not in VIA or type(entry["grantable"]) is not bool
                or not all(isinstance(entry[k], str) and entry[k] for k in ("grantee", "grantor"))
                or (entry["via"] == "direct" and entry["grantee"] != a["role"])
                or (entry["via"] == "public" and entry["grantee"] != "PUBLIC")):
            raise ValueError("invalid ACL entry")
    return dict(target, **data)
