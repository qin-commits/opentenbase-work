"""Answer contract for the parameterized MCP access-review prompt."""

import json

ROUTES = ("direct", "inherited", "public")
FLAGS = ("effective", "grant_option", "schema_usage")
FORMAT = ("输出 effective、grant_option、schema_usage 三个布尔值，以及 acl_routes 数组。"
          "acl_routes 每种生效的 ACL 来源最多列一次，只取 direct、inherited、public。"
          "membership_only 表示成员关系没有传递该权限。若返回 unsupported 或 not_found，四个字段均为 null。")


def observation(report):
    if report["status"] != "explained":
        return json.dumps(report, ensure_ascii=False)
    lines = [json.dumps({k: report[k] for k in FLAGS}), "每行包括授权来源 via、获授权角色和是否生效。"]
    for row in report["entries"]:
        lines.append(json.dumps({"via": row["via"], "grantee": row["grantee"], "active": row["via"] in ROUTES}))
    lines.append("只将 active 为 true 的行的 via 填入 acl_routes。")
    return "\n".join(lines)


def schema(observations):
    report = observations["privilege-explain"]
    measured = report["status"] == "explained"
    fields = {key: {"type": "boolean" if measured else "null"} for key in FLAGS}
    fields["acl_routes"] = {"type": "null"}
    if measured:
        count = len({row["via"] for row in report["entries"] if row["via"] in ROUTES})
        fields["acl_routes"] = {"type": "array", "items": {"enum": list(ROUTES)}, "minItems": count, "maxItems": count}
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


def verify(answer, observations):
    facts = json.loads(answer)
    report = observations["privilege-explain"]
    if not isinstance(facts, dict) or facts.keys() != {*FLAGS, "acl_routes"}:
        raise ValueError("权限工单字段不完整")
    if report["status"] != "explained":
        if any(v is not None for v in facts.values()):
            raise ValueError("不支持的对象需要保留未知值")
        return facts
    if any(type(facts[k]) is not bool or facts[k] != report[k] for k in FLAGS):
        raise ValueError("表权限、转授权或模式 USAGE 与原生检查不符")
    routes = facts["acl_routes"]
    expected = {e["via"] for e in report["entries"] if e["via"] in ROUTES}
    if not isinstance(routes, list) or any(r not in ROUTES for r in routes) or sorted(routes) != sorted(expected):
        raise ValueError("生效的 ACL 来源与目录记录不符")
    return facts
