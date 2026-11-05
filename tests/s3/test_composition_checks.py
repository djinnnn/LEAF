"""Mutation and disconnected-component controls for the four S3 rules/checks."""

import sys as _sys
from pathlib import Path as _Path
_TEST_ROOT = _Path(__file__).resolve().parents[2]
for _folder in ("src", "src/requirement-extraction", "src/retrieval", "src/rfc-preprocessor", "src/s3", "evaluation/s3", "src/formal-synthesis", "scripts"):
    _sys.path.insert(0, str(_TEST_ROOT / _folder))

import copy
import json
from pathlib import Path
import tempfile
import unittest

import test_constraint_composition as fixtures
from composition_checks import check_lowering
from graph_checks import check_graph
from executable_contracts import Contracts
from executable_composition import lower
from finite_execution import explore
from structured_input import index_unit
import run_s3_s4


class CompositionCheckTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        base = fixtures.ConstraintCompositionTests
        base.setUpClass()
        for key in ("packet", "profile", "graph", "ir", "input_path", "graph_path"):
            setattr(cls, key, getattr(base, key))

    def fixture(self, **kwargs):
        return fixtures.ConstraintCompositionTests.fixture(self, **kwargs)

    def reindex(self, packet):
        indices = [index_unit(u, f"control{i}") for i, u in enumerate(packet["units"])]
        for key in ("nodes", "bindings"):
            packet[key] = [r for index in indices for r in index[key]]
        packet["roots"] = [index["root"] for index in indices]

    def independent(self):
        packet, profile = self.fixture()
        for i, unit in enumerate(packet["units"]):
            unit["requirement"] = copy.deepcopy(packet["units"][0]["requirement"])
            condition = unit["requirement"]["body"]["args"]["condition"]
            restriction = {"kind": "call", "name": "equal", "args": {
                "left": {"kind": "ref", "name": "t"},
                "right": {"kind": "value", "value": "t0" if i == 0 else "t2"}}}
            # Start from the original template, not the first unit's restriction.
            if i == 1:
                condition = condition["args"]["items"][0]
            unit["requirement"]["body"]["args"]["condition"] = {
                "kind": "op", "name": "all", "args": {"items": [condition, restriction]}}
        self.reindex(packet)
        return packet, profile

    def test_rules_and_source_accounting_cover_actual_selected_requirements(self):
        self.assertEqual(self.ir["source_check"]["status"], "pass")
        self.assertEqual(len(self.ir["source_check"]["requirements"]), 2)
        self.assertTrue(all(r["rule"] in self.ir["relation_rules"] for r in self.ir["relations"]))
        choices = [r for r in self.ir["relations"] if r["kind"] == "choice"]
        self.assertTrue(choices)
        self.assertTrue(all(len(r["task"]["any"]) == 3 for r in choices))
        graph = explore(self.ir)
        check = check_graph(self.ir, graph)
        self.assertEqual(check["status"], "pass", check["errors"])
        self.assertEqual(check["checked_edges"], len(graph["edges"]))

    def test_source_check_rejects_scope_effect_choice_and_instance_mutations(self):
        def activation(ir):
            ir["obligations"][0]["activation"] = True
        def effect(ir):
            ir["operations"][0]["add"] = []
        def choice(ir):
            task = ir["obligations"][0]["task"]
            task["all"] = task.pop("any")
        def instance(ir):
            ir["obligations"].pop()
        def constraint(ir):
            next(o for o in ir["operations"] if o["temporal_guards"])["temporal_guards"] = []
        for mutate in (activation, effect, choice, instance, constraint):
            with self.subTest(mutate=mutate.__name__):
                ir = copy.deepcopy(self.ir)
                mutate(ir)
                check = check_lowering(ir, Contracts(ir["profile"], ir["source_input"], self.graph))
                self.assertEqual(check["status"], "failed")
                self.assertTrue(check["errors"])

    def test_graph_check_rejects_missing_edges_extra_effects_and_forged_fulfillment(self):
        original = explore(self.ir)
        missing = copy.deepcopy(original)
        missing["edges"].pop()
        self.assertEqual(check_graph(self.ir, missing)["status"], "failed")
        effect = copy.deepcopy(original)
        edge = next(e for e in effect["edges"] if e["kind"] == "operation")
        effect["states"][edge["to"]]["facts"].append(["abandoned", "t2"])
        self.assertEqual(check_graph(self.ir, effect)["status"], "failed")
        duty = copy.deepcopy(original)
        pending = next(d for s in duty["states"] for d in s["obligations"] if d["status"] == "pending")
        pending["status"] = "fulfilled"
        self.assertEqual(check_graph(self.ir, duty)["status"], "failed")
        self.assertEqual(check_graph(self.ir, explore(self.ir, max_states=2))["status"], "incomplete")

    def test_sequential_transfer_preserves_object_and_trigger_identity(self):
        packet, profile = self.fixture()
        second = packet["units"][1]
        condition = second["requirement"]["body"]["args"]["condition"]
        queued = {"kind": "call", "name": "is_queued", "args": {
            "transaction": {"kind": "ref", "name": "t"}}}
        second["requirement"]["body"]["args"]["condition"] = {
            "kind": "op", "name": "all", "args": {"items": [condition, queued]}}
        body = copy.deepcopy(packet["units"][0]["requirement"]["body"]["args"]["body"]["args"]["body"])
        body["name"] = "process"
        second["requirement"]["body"]["args"]["body"]["args"]["body"] = body
        predicate = copy.deepcopy(next(d for d in profile["definitions"] if d["source_call"] == "in_progress"))
        predicate.update(id="fixture.is_queued", source_call="is_queued",
                         expression={"fact": ["queued", {"arg": "transaction"}]})
        profile["definitions"].append(predicate)
        self.reindex(packet)
        ir = lower(packet, profile, self.graph)
        self.assertTrue(ir["transition_ready"], ir["blockers"])
        handoffs = [r for r in ir["relations"] if r["kind"] == "state_handoff"
                    and r["location"]["fact"] == ["queued", "t0"] and r["change"] == "add"]
        self.assertTrue(handoffs)
        self.assertTrue(all(r["substitution"]["equal_objects"] for r in handoffs))
        graph = explore(ir)
        queues = [e for e in graph["edges"] if e.get("contract") == "doq.queue"]
        self.assertTrue(any(e["activated_requirements"] for e in queues))
        for edge in queues:
            for trigger in edge["activated_requirements"]:
                self.assertEqual(trigger["occurrence"], "operation:" + edge["id"])
                self.assertIn("t0", trigger["substitution"].values())
        processing = [e for e in graph["edges"] if e.get("contract") == "doq.process"]
        self.assertTrue(processing)
        self.assertTrue(all(["queued", "t0"] in graph["states"][e["from"]]["facts"] for e in processing))

    def test_disjoint_objects_remain_separate_without_invented_edges(self):
        packet, profile = self.independent()
        ir = lower(packet, profile, self.graph)
        self.assertTrue(ir["transition_ready"], ir["blockers"])
        components = ir["connectivity"]["components"]
        self.assertEqual(len(components), 2)
        self.assertTrue(all(c["status"] == "independent_under_profile" for c in components))
        self.assertFalse(ir["connectivity"]["gaps"])
        self.assertFalse(any(len({s["unit_id"] for s in r["sources"]}) > 1 for r in ir["relations"]))

    def test_unknown_contract_prevents_independence_claim(self):
        packet, profile = self.independent()
        packet["units"][1]["requirement"]["body"]["args"]["body"]["args"]["body"]["name"] = "unknown_queue"
        self.reindex(packet)
        ir = lower(packet, profile, self.graph)
        self.assertFalse(ir["transition_ready"])
        self.assertTrue(ir["connectivity"]["gaps"])
        self.assertFalse(any(c["status"] == "independent_under_profile" for c in ir["connectivity"]["components"]))

    def test_shared_environment_prevents_false_independence(self):
        packet, profile = self.independent()
        profile["events"].append({"id": "coupled", "guard": True,
                                  "add": [["queued", "t0"], ["queued", "t2"]], "delete": []})
        ir = lower(packet, profile, self.graph)
        self.assertEqual(len(ir["connectivity"]["components"]), 1)

    def test_required_missing_or_unresolved_connection_is_a_gap_not_an_edge(self):
        for right, kind in (("fixture.constraint", "unresolved_connection"),
                            ("RFC:missing:U1", "missing_requirement")):
            with self.subTest(kind=kind):
                packet, profile = self.independent()
                profile["required_connections"] = [{"left": "fixture.positive", "right": right,
                                                     "reason": "Test expectation requiring further evidence."}]
                ir = lower(packet, profile, self.graph)
                self.assertFalse(ir["transition_ready"])
                self.assertTrue(any(g["kind"] == kind for g in ir["connectivity"]["gaps"]))
                self.assertEqual(len(ir["connectivity"]["components"]), 2)

    def test_text_relation_is_retained_as_unverified_not_auto_connected(self):
        packet, profile = self.independent()
        proposal = {"links": [{"id": "unverified", "kind": "same_occurrence",
                                "participants": packet["roots"]}]}
        ir = lower(packet, profile, self.graph, proposal)
        self.assertTrue(ir["transition_ready"])
        self.assertEqual(len(ir["connectivity"]["components"]), 2)
        self.assertTrue(any(g["kind"] == "unverified_relation_proposal" for g in ir["connectivity"]["gaps"]))

    def test_cli_saves_checks_even_when_a_requirement_is_blocked(self):
        with tempfile.TemporaryDirectory() as directory:
            profile = copy.deepcopy(self.profile)
            profile["definitions"] = []
            path = Path(directory) / "profile.json"
            path.write_text(json.dumps(profile))
            output = Path(directory) / "out"
            code = run_s3_s4.main([str(self.input_path), "--graph", str(self.graph_path),
                                   "--contract-profile", str(path), "--s3-only", "--output-dir", str(output)])
            self.assertEqual(code, 1)
            checks = json.loads((output / "checks.json").read_text())
            self.assertEqual(checks["source"]["status"], "accounted_with_gaps")
            self.assertEqual(checks["graph"]["status"], "not_generated")
            self.assertTrue(checks["connectivity"]["gaps"])


if __name__ == "__main__":
    unittest.main()
