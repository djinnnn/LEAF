"""Real reviewed S2 integration plus explicitly synthetic semantic controls."""

import sys as _sys
from pathlib import Path as _Path
_TEST_ROOT = _Path(__file__).resolve().parents[2]
for _folder in ("src", "src/requirement-extraction", "src/retrieval", "src/rfc-preprocessor", "src/s3", "evaluation/s3", "src/formal-synthesis", "scripts"):
    _sys.path.insert(0, str(_TEST_ROOT / _folder))

import copy
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
for directory in ("src/s3", "evaluation/s3", "scripts"):
    sys.path.insert(0, str(ROOT / directory))

from structured_input import load_structured, index_unit
from executable_contracts import load_graph
from executable_composition import lower, enabled_actions
from finite_execution import explore
from rfc9250_contract_profile import make_profile, QUEUE, FAILURE
import run_s3_s4


class ConstraintCompositionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.input_path = ROOT / "tests/fixtures/s2/rfc9250-reviewed-stability-2.json"
        cls.graph_path = ROOT / "tests/fixtures/document-graphs/rfc9250-depth1.json"
        cls.packet = load_structured(cls.input_path, graph_path=cls.graph_path)
        cls.graph = load_graph(cls.input_path, cls.packet, cls.graph_path)
        cls.profile = make_profile(cls.packet)
        cls.ir = lower(cls.packet, cls.profile, cls.graph)

    def test_actual_s2_has_checked_cross_requirement_state_dependencies(self):
        dependencies = [r for r in self.ir["relations"] if r["kind"] == "changes_applicability"]
        self.assertTrue(dependencies)
        self.assertTrue(any({s["unit_id"] for s in r["sources"]} == {QUEUE, FAILURE}
                            for r in dependencies))
        bindings = {b["id"]: b for b in self.packet["bindings"]}
        objects = self.profile["objects"]
        for occurrence in self.ir["operation_occurrences"]:
            if not occurrence["scope_possible"]:
                continue
            values = {bindings[b]["name"]: v for b, v in occurrence["substitution"].items()}
            self.assertEqual(objects[values["t"]]["fields"]["connection"], values["c"])
        for relation in dependencies:
            self.assertEqual(relation["change"], "delete")
            self.assertEqual(relation["location"]["fact"][0], "active")
            self.assertTrue(relation["substitution"]["equal_objects"])
            self.assertTrue(relation["consumer_condition_sources"])
            self.assertTrue(relation["effect_basis"]["assumption_ids"])

    def test_only_after_without_behavior_basis_blocks_instead_of_inventing_permission(self):
        profile = copy.deepcopy(self.profile)
        next(d for d in profile["definitions"] if d["source_call"] == "process").pop(
            "constraint_capability")
        ir = lower(self.packet, profile, self.graph)
        self.assertFalse(ir["transition_ready"])
        self.assertTrue(any(b["kind"] == "behavior_basis" for b in ir["blockers"]))
        with self.assertRaises(ValueError):
            explore(ir)

    def test_ambiguous_contract_keeps_alternatives_and_rolls_back_partial_unit(self):
        profile = copy.deepcopy(self.profile)
        other = copy.deepcopy(next(d for d in profile["definitions"] if d["source_call"] == "reply"))
        other["id"] = "alternative.reply"
        other["delete"] = []
        profile["definitions"].append(other)
        ir = lower(self.packet, profile, self.graph)
        self.assertFalse(ir["transition_ready"])
        task = next(d for d in ir["dependencies"] if d.get("reason") == "ambiguous_contract")
        self.assertEqual({d["id"] for d in task["candidates"]}, {"doq.reply", "alternative.reply"})
        self.assertFalse(any(s["unit_id"] == QUEUE for o in ir["operations"] for s in o["sources"]))
        self.assertFalse(any(d["source"]["unit_id"] == QUEUE for d in ir["requirement_instances"]))

    def test_explicit_alternatives_are_not_conflicts_or_extra_authorizations(self):
        task = {"all": [{"any": [{"action": "a"}, {"action": "b"}]}, {"action": "c"}]}
        self.assertEqual(enabled_actions(task, frozenset()), {"a", "b", "c"})
        self.assertEqual(enabled_actions(task, {"a"}), {"c"})
        self.assertEqual(enabled_actions(task, {"a", "c"}), set())
        graph = explore(self.ir)
        self.assertFalse(graph["composition_findings"]["findings"])
        self.assertTrue(any(r["kind"] == "effect_interference" for r in self.ir["relations"]))

    def test_contradictory_atomic_effects_are_blocked_with_locations_and_sources(self):
        profile = copy.deepcopy(self.profile)
        operation = next(d for d in profile["definitions"] if d["source_call"] == "queue")
        operation["delete"] = copy.deepcopy(operation["add"])
        ir = lower(self.packet, profile, self.graph)
        self.assertFalse(ir["transition_ready"])
        conflict = next(b for b in ir["blockers"] if b["kind"] == "effect_conflict")
        self.assertEqual(conflict["unit_id"], QUEUE)
        self.assertEqual(conflict["details"]["locations"], [["queued", "t0"]])
        self.assertTrue(conflict["details"]["evidence"])
        self.assertTrue(conflict["details"]["assumption_ids"])

    def test_early_failure_witnesses_stranded_duty_without_discarding_it(self):
        ir = lower(self.packet, make_profile(self.packet, "early_failure"), self.graph)
        graph = explore(ir)
        findings = graph["composition_findings"]["findings"]
        self.assertTrue(findings)
        finding = next(f for f in findings if f["source"]["unit_id"] == QUEUE)
        self.assertTrue(finding["substitution"])
        self.assertTrue(finding["trace"])
        self.assertEqual(finding["trace"][-1]["to"], finding["state"])
        self.assertEqual(finding["status"], "witnessed_under_finite_profile")
        for a, b in zip(finding["trace"], finding["trace"][1:]):
            self.assertEqual(a["to"], b["from"])
        self.assertEqual(explore(ir, max_states=2)["composition_findings"],
                         {"status": "incomplete", "findings": []})

    def fixture(self, *, delayed_constraint=False):
        """Synthetic scope controls, NOT accepted extra RFC requirements."""
        packet = copy.deepcopy(self.packet)
        source = next(u for u in packet["units"] if u["semantic_unit_id"] == QUEUE)
        tree = source["requirement"]
        choice = tree["body"]["args"]["body"]["args"]["body"]
        queue = choice["args"]["items"][0]["args"]["items"][0]
        event = choice["args"]["items"][0]["args"]["items"][1]["args"]["event"]
        units = []
        for name, body in (
            ("fixture.positive", queue),
            ("fixture.constraint", {"kind": "op", "name": "only_after",
                                    "args": {"body": queue, "event": event}}),
        ):
            unit = copy.deepcopy(source)
            unit["semantic_unit_id"] = name
            requirement = copy.deepcopy(tree)
            requirement["body"]["args"]["body"]["args"]["body"] = copy.deepcopy(body)
            if delayed_constraint and name == "fixture.constraint":
                requirement["body"]["args"]["condition"] = {
                    "kind": "call", "name": "fails", "args": {
                        "connection": {"kind": "ref", "name": "c"}}}
            unit["requirement"] = requirement
            units.append(unit)
        packet["units"] = units
        indices = [index_unit(u, f"f{i}") for i, u in enumerate(units)]
        for key in ("nodes", "bindings"):
            packet[key] = [row for index in indices for row in index[key]]
        packet["roots"] = [index["root"] for index in indices]
        profile = copy.deepcopy(self.profile)
        profile["unit_ids"] = [u["semantic_unit_id"] for u in units]
        template = copy.deepcopy(profile["requirement_semantics"][0])
        profile["requirement_semantics"] = [{**template, "unit_id": uid} for uid in profile["unit_ids"]]
        profile["events"] = [e for e in profile["events"] if e["id"] != "failure-0"]
        return packet, profile

    def test_separate_requirement_constraint_actually_changes_config_edges(self):
        packet, profile = self.fixture()
        ir = lower(packet, profile, self.graph)
        self.assertTrue(ir["transition_ready"])
        self.assertTrue(any(r["kind"] == "same_operation" for r in ir["relations"]))
        graph = explore(ir)
        queues = [e for e in graph["edges"] if e.get("contract") == "doq.queue"]
        self.assertTrue(queues)
        for edge in queues:
            state = graph["states"][edge["from"]]
            self.assertIn(["handshake", "server0", "c0"], state["facts"])
            self.assertTrue(edge["applied_constraints"])
            self.assertTrue(edge["enabled_by"])
            self.assertTrue(edge["effect_basis"])
            self.assertEqual(edge["delta"]["add"], [["queued", "t0"]])
        # No eventual obligation is manufactured for a pure ordering constraint.
        contexts = {d["id"] for d in ir["requirement_instances"]
                    if d["kind"] == "constraint_context"}
        self.assertTrue(contexts)
        self.assertFalse(contexts & set(graph["activated_obligations"]))

    def test_inactive_constraint_does_not_widen_its_scope(self):
        packet, profile = self.fixture(delayed_constraint=True)
        ir = lower(packet, profile, self.graph)
        graph = explore(ir)
        queues = [e for e in graph["edges"] if e.get("contract") == "doq.queue"]
        self.assertTrue(any(["handshake", "server0", "c0"] not in
                            graph["states"][e["from"]]["facts"] for e in queues))
        self.assertTrue(all(not e["applied_constraints"] for e in queues))

    def test_jointly_incompatible_constraints_produce_a_witness_not_silent_priority(self):
        packet, profile = self.fixture()
        opposite = copy.deepcopy(packet["units"][1])
        opposite["semantic_unit_id"] = "fixture.opposite-constraint"
        args = opposite["requirement"]["body"]["args"]["body"]["args"]["body"]["args"]
        args["event"] = {"kind": "op", "name": "not", "args": {"body": args["event"]}}
        packet["units"].append(opposite)
        index = index_unit(opposite, "f2")
        for key in ("nodes", "bindings"):
            packet[key].extend(index[key])
        packet["roots"].append(index["root"])
        profile["unit_ids"].append(opposite["semantic_unit_id"])
        profile["requirement_semantics"].append({**profile["requirement_semantics"][1],
                                                  "unit_id": opposite["semantic_unit_id"]})
        ir = lower(packet, profile, self.graph)
        # The relation is fully specified; emptiness of its enabled behavior is a
        # semantic finding, not missing syntax or permission to drop a constraint.
        self.assertTrue(ir["transition_ready"])
        graph = explore(ir)
        self.assertFalse(any(e["kind"] == "operation" for e in graph["edges"]))
        finding = graph["composition_findings"]["findings"][0]
        self.assertEqual(finding["source"]["unit_id"], "fixture.positive")
        self.assertTrue(finding["trace"])
        operation = next(o for o in ir["operations"] if o["arguments"] == {
            "agent": "server0", "transaction": "t0"})
        self.assertTrue(any(g["condition"].get("not") for g in operation["temporal_guards"]))
        self.assertTrue(any(g["condition"].get("fact") for g in operation["temporal_guards"]))

    def test_s3_cli_emits_composition_and_transitions_without_s4(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "s3"
            code = run_s3_s4.main([
                str(self.input_path), "--graph", os.path.relpath(self.graph_path),
                "--s3-only", "--output-dir", str(output)])
            self.assertEqual(code, 0)
            report = json.loads((output / "report.json").read_text())
            self.assertEqual(report["status"], "composed")
            self.assertEqual(report["s4_status"], "not_requested")
            self.assertTrue(report["relations"])
            self.assertTrue((output / "composition.json").exists())
            self.assertTrue((output / "transitions.json").exists())
            self.assertFalse((output / "model.maude").exists())


if __name__ == "__main__":
    unittest.main()
