"""Check a planned single-node stop and restart against three independent inspections."""

from snapshot_diff import SOURCES, observations

EXPECTED = {"before": "running", "during": "stopped", "after": "running"}


def verdict(violated, incomplete):
    if violated:
        return "violated"
    return "inconclusive" if incomplete else "met"


def target_check(samples, node):
    phases = {}
    endpoints = set()
    violated = False
    incomplete = False
    for phase, sample in samples.items():
        expected = EXPECTED[phase]
        rows = None
        if sample.coverage["control"] == "available":
            rows = [{"endpoint": endpoint, "state": state}
                    for (name, endpoint), state in sorted(sample.index["control"].items()) if name == node]
            endpoints.update(row["endpoint"] for row in rows)
            if len(rows) != 1:
                violated = True
            elif rows[0]["state"] == "unknown":
                incomplete = True
            elif rows[0]["state"] != expected:
                violated = True
        else:
            incomplete = True
            # A complete count can rule out the requested state even without identifying a node.
            if sample.summary and sample.summary[expected] == sample.summary["unknown"] == 0:
                violated = True
        phases[phase] = {"expected": expected, "matches": rows, "summary": sample.summary}
    return {"verdict": verdict(violated or len(endpoints) > 1, incomplete), "phases": phases}


def stable_members(samples, source, exclude=None):
    visible = {phase: sample.index[source] for phase, sample in samples.items()
               if sample.coverage[source] == "available"}
    keys = sorted({key for index in visible.values() for key in index if key[0] != exclude})
    exceptions = []
    violated = False
    incomplete = len(visible) < len(samples)
    for name, endpoint in keys:
        values = {phase: index.get((name, endpoint)) for phase, index in visible.items()}
        present = [v for v in values.values() if v is not None]
        known = [v for v in present if v != "unknown"]
        changed = len(present) != len(values) or any(v != known[0] for v in known[1:])
        unknown = len(known) != len(present)
        if changed or unknown:
            exceptions.append({"name": name, "endpoint": endpoint, "observations": values,
                               "verdict": verdict(changed, unknown)})
        violated |= changed
        incomplete |= unknown
    return {"verdict": verdict(violated, incomplete), "observed_endpoints": len(keys),
            "exceptions": exceptions}


def maintenance_check(before, during, after, node):
    samples = observations(before=before, during=during, after=after)
    checks = {"target_cycle": target_check(samples, node),
              "other_control_nodes": stable_members(samples, "control", exclude=node),
              "catalog": stable_members(samples, "catalog")}
    results = [check["verdict"] for check in checks.values()]
    return {"verdict": verdict("violated" in results, "inconclusive" in results), "node": node,
            "instances": {phase: sample.instance for phase, sample in samples.items()},
            "coverage": {source: {phase: sample.coverage[source] for phase, sample in samples.items()}
                         for source in SOURCES}, "checks": checks}
