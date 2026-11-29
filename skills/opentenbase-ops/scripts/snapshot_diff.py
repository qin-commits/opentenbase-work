"""Compare two inspect results, using each source only where both observations support it."""
from collections import Counter, defaultdict

STATES = ("running", "stopped", "unknown")
COUNTS = ("total", *STATES)
SOURCES = ("control", "catalog")

def source_schema(success_fields, optional=None):
    return {
        "type": "object", "required": ["ok"],
        "properties": {"ok": {"type": "boolean"}, **success_fields, **(optional or {})},
        "if": {"properties": {"ok": {"const": True}}}, "then": {"required": list(success_fields)},
    }


COUNT = {"type": "integer", "minimum": 0}
CONTROL_SCHEMA = source_schema(
    {**dict.fromkeys(COUNTS, COUNT), "state": {"enum": [*STATES, "degraded"]},
     "details_available": {"type": "boolean"}},
    {"instance": {"type": ["string", "null"], "minLength": 1}},
)
CATALOG_SCHEMA = source_schema({"count": COUNT})
ROW_SCHEMA = {
    "type": "object", "required": ["name", "endpoint", "state", "type", "sources"],
    "properties": {
        "name": {"type": "string", "minLength": 1}, "endpoint": {"type": "string", "minLength": 1},
        "state": {"enum": [*STATES, None]}, "type": {"type": ["string", "null"]},
        "sources": {"type": "array", "items": {"enum": list(SOURCES)}, "minItems": 1, "uniqueItems": True},
    },
}
SNAPSHOT_SCHEMA = {
    "type": "object", "required": ["sources", "nodes"],
    "properties": {
        "sources": {"type": "object", "required": list(SOURCES), "properties": {"control": CONTROL_SCHEMA, "catalog": CATALOG_SCHEMA}},
        "nodes": {"type": "array", "items": ROW_SCHEMA},
    },
}


def state_from_counts(counts):
    if counts["unknown"] == counts["total"]:
        return "unknown"
    if counts["running"] == counts["total"]:
        return "running"
    if counts["stopped"] == counts["total"]:
        return "stopped"
    return "degraded"


def check(condition, message):
    if not condition:
        raise ValueError(message)


class Observation:
    def __init__(self, report):
        check(isinstance(report, dict) and isinstance(report.get("sources"), dict)
              and isinstance(report.get("nodes"), list), "需要 inspect 的 result 对象")
        sources = report["sources"]
        for name in SOURCES:
            check(isinstance(sources.get(name), dict) and type(sources[name].get("ok")) is bool,
                  f"sources.{name}.ok 必须是布尔值")
        control, catalog = sources["control"], sources["catalog"]
        check(control["ok"] or catalog["ok"], "至少需要一侧成功的巡检证据")
        self.summary = None
        self.instance = None
        self.coverage = {"control": "unavailable", "catalog": "unavailable"}
        if control["ok"]:
            check(type(control.get("details_available")) is bool, "缺少控制面明细标志")
            check(all(type(control.get(k)) is int and control[k] >= 0 for k in COUNTS), "控制面计数无效")
            check(sum(control[k] for k in STATES) == control["total"]
                  and control.get("state") == state_from_counts(control), "控制面汇总互相矛盾")
            self.summary = {k: control[k] for k in ("state", *COUNTS)}
            self.instance = control.get("instance")
            check(self.instance is None or isinstance(self.instance, str) and self.instance, "实例名无效")
            self.coverage["control"] = "available" if control["details_available"] else "summary_only"
        if catalog["ok"]:
            check(type(catalog.get("count")) is int and catalog["count"] >= 0, "目录计数无效")
            self.coverage["catalog"] = "available"

        status = {}
        types = defaultdict(list)
        for i, row in enumerate(report["nodes"]):
            check(isinstance(row, dict) and all(isinstance(row.get(k), str) and row[k] for k in ("name", "endpoint"))
                  and "state" in row and "type" in row, f"节点第 {i + 1} 行缺少名称、端点或状态字段")
            evidence = row.get("sources")
            check(isinstance(evidence, list) and evidence and all(v in SOURCES for v in evidence)
                  and len(set(evidence)) == len(evidence), "节点来源无效")
            key = row["name"], row["endpoint"]
            if "control" in evidence:
                check(self.coverage["control"] == "available" and row["state"] in STATES and key not in status,
                      "控制面节点重复或与可见性不符")
                status[key] = row["state"]
            else:
                check(row["state"] is None, "仅目录可见的行必须保留未知状态")
            if "catalog" in evidence:
                check(catalog["ok"] and isinstance(row["type"], str), "目录行与目录证据不符")
                types[key].append(row["type"])
            else:
                check(row["type"] is None, "缺少目录证据的行不能指定目录类型")
        if self.coverage["control"] == "available":
            observed = Counter(status.values())
            check(all(observed[k] == control[k] for k in STATES), "控制面明细与汇总计数不一致")
        if catalog["ok"]:
            check(sum(map(len, types.values())) == catalog["count"], "目录明细与登记数量不一致")
        # Preserve multiplicity for planes with several registrations at the same endpoint.
        self.index = {"control": status, "catalog": {key: sorted(values) for key, values in types.items()}}


def observations(**reports):
    samples = {}
    for phase, report in reports.items():
        try:
            samples[phase] = Observation(report)
        except ValueError as exc:
            raise ValueError(f"{phase}: {exc}") from exc
    if len({sample.instance for sample in samples.values() if sample.instance}) > 1:
        raise ValueError("巡检报告的实例名称不同")
    return samples


def compare(before, after):
    samples = observations(before=before, after=after)
    first, last = samples["before"], samples["after"]
    coverage = {}
    changes = []
    for source in SOURCES:
        left, right = first.coverage[source], last.coverage[source]
        comparable = left == right == "available"
        coverage[source] = {"before": left, "after": right, "comparable": comparable}
        if not comparable:
            continue
        old, new = first.index[source], last.index[source]
        for key in sorted(old.keys() | new.keys()):
            if old.get(key) == new.get(key):
                continue
            if key not in old:
                kind = "added"
            elif key not in new:
                kind = "removed"
            else:
                kind = "state_changed" if source == "control" else "registration_changed"
            changes.append({"source": source, "kind": kind, "name": key[0], "endpoint": key[1],
                            "before": old.get(key), "after": new.get(key)})

    summary_changed = first.summary is not None and last.summary is not None and first.summary != last.summary
    if changes or summary_changed:
        verdict = "changed"
    elif all(s["comparable"] for s in coverage.values()):
        verdict = "unchanged"
    else:
        verdict = "inconclusive"
    return {"verdict": verdict, "instance": {"before": first.instance, "after": last.instance},
            "coverage": coverage, "control_summary": {"before": first.summary, "after": last.summary},
            "changes": changes}
