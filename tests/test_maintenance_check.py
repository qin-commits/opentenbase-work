"""Single-node work order acceptance through the installed operations contract."""
import itertools
import json
import sys
import unittest

from harness import ROOT, Sandbox

sys.path.insert(0, str(ROOT / "demo"))
from build_walkthrough import REVIEW_PHASES, maintenance_request, read_data, verify_work_orders
from maintenance_check import maintenance_check
from snapshot_diff import state_from_counts


def set_state(report, name, state):
    control = report["sources"]["control"]
    row = next(r for r in report["nodes"] if r["name"] == name)
    control[row["state"]] -= 1
    control[state] += 1
    control["state"] = state_from_counts(control)
    row["state"] = state


def hide_details(report):
    report["sources"]["control"]["details_available"] = False
    for row in report["nodes"]:
        row.update(state=None, sources=["catalog"])


class MaintenanceCheck(unittest.TestCase):
    def setUp(self):
        self.captures, self.events = read_data()
        self.args = maintenance_request(self.captures)["arguments"]

    def evaluate(self):
        return maintenance_check(**self.args)

    def test_real_records_match_three_distinct_acceptance_criteria(self):
        result = self.evaluate()
        self.assertEqual(result["verdict"], "met")
        cycle = result["checks"]["target_cycle"]["phases"]
        self.assertEqual([p["matches"] for p in cycle.values()],
                         [[dict(endpoint="127.0.0.1:11009", state=s)] for s in ("running", "stopped", "running")])
        self.assertEqual(result["checks"]["other_control_nodes"], dict(verdict="met", observed_endpoints=3, exceptions=[]))
        self.assertEqual(result["checks"]["catalog"], dict(verdict="met", observed_endpoints=4, exceptions=[]))

    def test_restored_baseline_can_hide_a_missed_stop_or_an_extra_stopped_dn(self):
        self.args["during"] = self.args["before"]
        self.assertEqual(self.evaluate()["checks"]["target_cycle"]["verdict"], "violated")
        self.args["during"] = self.captures["work-during"][0]["result"]
        set_state(self.args["during"], "dn0001", "stopped")
        checks = self.evaluate()["checks"]
        self.assertEqual(checks["target_cycle"]["verdict"], "met")
        self.assertEqual(checks["other_control_nodes"]["exceptions"], [
            dict(name="dn0001", endpoint="127.0.0.1:11006", verdict="violated",
                 observations=dict(before="running", during="stopped", after="running"))])

    def test_missing_unknown_and_duplicate_target_are_distinguished(self):
        self.args["node"] = "dn9999"
        self.assertEqual(self.evaluate()["checks"]["target_cycle"]["phases"]["before"]["matches"], [])
        self.assertEqual(self.evaluate()["verdict"], "violated")
        self.args["node"] = "dn0002"
        set_state(self.args["after"], "dn0002", "unknown")
        self.assertEqual(self.evaluate()["verdict"], "inconclusive")
        self.args["after"]["nodes"][0]["name"] = "dn0002"
        self.assertEqual(len(self.evaluate()["checks"]["target_cycle"]["phases"]["after"]["matches"]), 2)
        self.assertEqual(self.evaluate()["verdict"], "violated")

    def test_changed_endpoint_and_transient_catalog_multiplicity(self):
        report = self.args["during"]
        target = next(row for row in report["nodes"] if row["name"] == "dn0002")
        target["endpoint"] = "127.0.0.2:11009"
        report["nodes"].append(dict(report["nodes"][0], state=None, sources=["catalog"]))
        report["sources"]["catalog"]["count"] += 1
        checks = self.evaluate()["checks"]
        self.assertEqual(checks["target_cycle"]["verdict"], "violated")
        self.assertEqual(checks["other_control_nodes"]["verdict"], "met")
        duplicates, removed, added = checks["catalog"]["exceptions"]
        self.assertEqual(duplicates["observations"], dict(before=["C"], during=["C","C"], after=["C"]))
        self.assertIsNone(removed["observations"]["during"])
        self.assertIsNone(added["observations"]["before"])

    def test_partial_control_counts_can_rule_out_a_stop(self):
        report = self.args["during"]
        hide_details(report)
        result = self.evaluate()
        self.assertEqual(result["coverage"]["control"]["during"], "summary_only")
        self.assertIsNone(result["checks"]["target_cycle"]["phases"]["during"]["matches"])
        self.assertEqual(result["verdict"], "inconclusive")
        report["sources"]["control"].update(stopped=0, running=4, state="running")
        self.assertEqual(self.evaluate()["verdict"], "violated")
        report["sources"]["control"].update(running=3, unknown=1, state="degraded")
        self.assertEqual(self.evaluate()["verdict"], "inconclusive")

    def test_other_node_stability_with_unknown_states_against_all_completions(self):
        states = ("running", "stopped", "unknown")
        for observed in itertools.product(states, repeat=3):
            for phase, value in zip(("before","during","after"), observed):
                set_state(self.args[phase], "dn0001", value)
            # Independent oracle: enumerate every real state hidden by an unknown observation.
            possible = [states[:2] if v == "unknown" else (v,) for v in observed]
            outcomes = {len(set(row)) == 1 for row in itertools.product(*possible)}
            expected = "met" if outcomes == {True} else "violated" if outcomes == {False} else "inconclusive"
            self.assertEqual(self.evaluate()["verdict"], expected, observed)

    def test_two_later_catalog_samples_prove_drift_even_when_baseline_is_missing(self):
        before = self.args["before"]
        before["sources"]["catalog"] = {"ok": False}
        for row in before["nodes"]:
            row.update(type=None, sources=["control"])
        self.assertEqual(self.evaluate()["verdict"], "inconclusive")
        self.args["after"]["nodes"][0]["type"] = "D"
        result = self.evaluate()
        self.assertEqual(result["verdict"], "violated")
        changed, = result["checks"]["catalog"]["exceptions"]
        self.assertEqual(changed["observations"], {"during": ["C"], "after": ["D"]})

    def test_files_json_and_invalid_inputs_do_not_contact_database(self):
        box = Sandbox()
        self.addCleanup(box.tmp.cleanup)
        flags = ["--node", self.args["node"]]
        for phase, label in REVIEW_PHASES.items():
            path = box.path / (phase + ".json")
            path.write_text(json.dumps(self.args[phase] if phase == "during" else self.captures[label][0]))
            flags.extend(["--"+phase, str(path)])
        self.assertEqual(box.run("maintenance-check", *flags), box.call("maintenance-check", **self.args))
        required = self.args.copy()
        del required["node"]
        self.assertEqual(box.call("maintenance-check", **required)[0], 2)
        for args in (dict(self.args, apply=True), dict(self.args, during=str(path)), dict(self.args, node="")):
            self.assertEqual(box.call("maintenance-check", **args)[0], 2)
        self.args["after"]["sources"]["control"]["instance"] = "different"
        self.assertEqual(box.call("maintenance-check", **self.args)[0], 2)
        self.assertEqual(box.calls(), [])

    def test_record_validator_detects_a_substituted_middle_sample_or_changed_verdict(self):
        from copy import deepcopy
        for tamper in ("arguments", "response", "direct_sql"):
            rows = deepcopy(self.events["work"])
            review = next(row for _, row in rows if row.get("name") == "maintenance-check")
            if tamper == "arguments":
                review["arguments"]["during"] = review["arguments"]["before"]
            elif tamper == "response":
                review["response"]["result"]["checks"]["catalog"]["verdict"] = "violated"
            else:
                next(row for _, row in rows if row["event"] == "restored")["direct_sql"] = 0
            with self.subTest(tamper=tamper), self.assertRaises(ValueError):
                verify_work_orders(self.captures, rows)
