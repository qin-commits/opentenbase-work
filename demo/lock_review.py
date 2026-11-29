"""Check the model's coordinator lock triage against one tool result."""
import json


def schema(observations):
    report = observations["lock-waits"]
    rows = report["waiters"]
    candidates = {r["pid"] for r in rows} | {p for r in rows for p in r["blocker_pids"] if p}
    endpoints = report["terminal_blocker_pids"]
    items = {"type": "integer"}
    if candidates:
        items["enum"] = sorted(candidates)
    roots = ({"type": "array", "items": items, "minItems": len(endpoints), "maxItems": len(endpoints)}
             if endpoints is not None else {"type": "null"})
    fields = {"waiter_count": {"type": "integer"}, "terminal_blocker_pids": roots,
              "prepared_transaction_blocker": {"type": "boolean"}}
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


def verify(answer, observations):
    facts = json.loads(answer)
    report = observations["lock-waits"]
    if (not isinstance(facts, dict) or set(facts) != {"waiter_count", "terminal_blocker_pids", "prepared_transaction_blocker"}
            or type(facts["waiter_count"]) is not int or facts["waiter_count"] != report["waiter_count"]):
        raise ValueError("等待数量与数据库报告不符")
    if facts["prepared_transaction_blocker"] is not report["prepared_transaction_blocker"]:
        raise ValueError("准备事务阻塞标志与工具观测不符")
    expected = report["terminal_blocker_pids"]
    value = facts["terminal_blocker_pids"]
    if expected is None:
        if value is not None:
            raise ValueError("采样截断时链终点应为 null")
    elif not isinstance(value, list) or not all(type(p) is int for p in value) or sorted(value) != expected:
        raise ValueError("等待链终点与本次工具观测不符")
    return facts
