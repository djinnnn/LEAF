"""Three satisfaction kinds, ambiguous meanings, and enforcement/check separation."""

import sys as _sys
from pathlib import Path as _Path
_TEST_ROOT = _Path(__file__).resolve().parents[2]
for _folder in ("src", "src/requirement-extraction", "src/retrieval", "src/rfc-preprocessor", "src/s3", "evaluation/s3", "src/formal-synthesis", "scripts"):
    _sys.path.insert(0, str(_TEST_ROOT / _folder))

import copy
import json
from pathlib import Path
import shutil
import tempfile
import unittest

from test_executable_pipeline import ROOT
from structured_input import load_structured
from executable_contracts import Contracts, load_graph
from executable_composition import lower
from finite_execution import explore
from satisfaction_semantics import check_semantics
from composition_checks import check_lowering
from graph_checks import check_graph
from rfc9250_contract_profile import make_profile, MESSAGE_ID, QUEUE, FAILURE
from finite_maude import emit, verify
from verification_feedback import feedback
import run_s3_s4


class SatisfactionSemanticsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.input_path = ROOT / "tests/fixtures/s2/rfc9250-reviewed-stability-2.json"
        cls.graph_path = ROOT / "tests/fixtures/document-graphs/rfc9250-depth1.json"
        cls.packet = load_structured(cls.input_path, graph_path=cls.graph_path)
        cls.graph = load_graph(cls.input_path, cls.packet, cls.graph_path)

    def profile(self, role="normative"):
        profile = make_profile(self.packet, include_message_id=True)
        profile["model_role"] = role
        profile["unit_ids"] = [MESSAGE_ID]
        profile["events"] = [e for e in profile["events"] if e["id"] in {"prepare-query-0", "send-query-0"}]
        return profile

    def compile(self, profile):
        ir = lower(self.packet, profile, self.graph)
        self.assertTrue(ir["transition_ready"], ir["blockers"])
        return ir, explore(ir)

    def test_same_constraints_filter_normative_steps_and_detect_monitored_steps(self):
        normative, legal = self.compile(self.profile())
        monitor, candidate = self.compile(self.profile("monitor"))
        self.assertEqual(normative["semantic_constraints"], monitor["semantic_constraints"])
        self.assertEqual(normative["environment"], monitor["environment"])
        self.assertEqual(check_graph(monitor, candidate)["status"], "pass")
        self.assertFalse(check_semantics(normative, legal)["findings"])
        self.assertTrue(any(e["id"] == "send-query-0" for e in legal["edges"]))
        report = check_semantics(monitor, candidate)
        self.assertEqual(report["status"], "counterexample")
        finding = report["findings"][0]
        self.assertEqual([e["id"] for e in finding["trace"]], ["prepare-query-0", "send-query-0"])
        self.assertEqual(set(finding["substitution"].values()), {"q0", "c0"})
        self.assertEqual(finding["source"]["unit_id"], MESSAGE_ID)

    def test_check_does_not_trust_guards_or_precomputed_violation_annotations(self):
        ir, graph = self.compile(self.profile("monitor"))
        for edge in graph["edges"]:
            edge["semantic_violations"] = []
        for state in graph["states"]:
            state["violations"] = []
        self.assertEqual(check_semantics(ir, graph)["status"], "counterexample")

    def test_late_assignment_cannot_erase_an_earlier_bad_send(self):
        profile = self.profile("monitor")
        # Synthetic scheduler control: preparation remains available after send.
        next(e for e in profile["events"] if e["id"] == "send-query-0")["delete"] = []
        ir, graph = self.compile(profile)
        self.assertTrue(any(["sent_query", "q0", "c0"] in s["facts"] and
                            ["message_id", "q0.message-id", 0] in s["facts"] and s["violations"]
                            for s in graph["states"]))
        self.assertFalse(graph["activated_obligations"])
        self.assertTrue(check_semantics(ir, graph)["findings"])

    def test_missing_and_competing_interpretations_remain_unresolved(self):
        for ambiguous in (False, True):
            profile = self.profile()
            original = copy.deepcopy(next(r for r in profile["requirement_semantics"] if r["unit_id"] == MESSAGE_ID))
            profile["requirement_semantics"] = [r for r in profile["requirement_semantics"] if r["unit_id"] != MESSAGE_ID]
            if ambiguous:
                profile["requirement_semantics"].append({
                    "unit_id": MESSAGE_ID, "path": original["path"], "status": "ambiguous",
                    "reason": "Synthetic competing temporal interpretations; no interpretation selected.",
                    "candidates": [{"id": "before", **original}, {"id": "after", **original, "phase": "after"}]})
            ir = lower(self.packet, profile, self.graph)
            self.assertFalse(ir["transition_ready"])
            gap = ir["semantic_unresolved"][0]
            self.assertEqual(gap["details"]["status"], "ambiguous" if ambiguous else "unresolved")
            if ambiguous:
                self.assertEqual(len(gap["details"]["interpretations"][0]["candidates"]), 2)
            self.assertFalse(ir["operations"])
            with self.assertRaises(ValueError):
                explore(ir)

    def test_ambiguity_does_not_discard_other_resolved_requirements(self):
        profile = make_profile(self.packet, include_message_id=True)
        decision = next(r for r in profile["requirement_semantics"] if r["unit_id"] == MESSAGE_ID)
        decision.update(status="ambiguous", candidates=[{"kind": "step"}, {"kind": "trace"}])
        ir = lower(self.packet, profile, self.graph)
        self.assertEqual({d["source"]["unit_id"] for d in ir["obligations"]}, {QUEUE, FAILURE})
        self.assertTrue(ir["semantic_unresolved"])
        self.assertTrue(any(c["kind"] == "trace" for c in ir["semantic_constraints"]))

    def test_anchor_and_event_binding_must_be_explicit_and_typed(self):
        for mutation in ("anchor", "missing_event", "wrong_object"):
            profile = self.profile()
            decision = next(r for r in profile["requirement_semantics"] if r["unit_id"] == MESSAGE_ID)
            event = next(e for e in profile["events"] if e["id"] == "send-query-0")
            if mutation == "anchor":
                decision["anchor"] = "/invented"
            elif mutation == "missing_event":
                event.pop("semantic_event")
            else:
                event["semantic_event"]["arguments"]["message"] = "c0"
            ir = lower(self.packet, profile, self.graph)
            self.assertFalse(ir["transition_ready"], mutation)
            self.assertTrue(ir["semantic_unresolved"])

    def test_wrong_effect_does_not_redefine_the_satisfaction_predicate(self):
        profile = self.profile("monitor")
        setter = next(d for d in profile["definitions"] if d["source_call"] == "set")
        setter.update(add=[], delete=[])
        ir, graph = self.compile(profile)
        self.assertEqual(ir["source_check"]["status"], "pass")
        self.assertTrue(check_semantics(ir, graph)["findings"])

    def test_before_and_after_are_distinct_interpretations_of_the_same_step(self):
        for phase, violates in (("before", True), ("after", False)):
            profile = self.profile("monitor")
            next(r for r in profile["requirement_semantics"] if r["unit_id"] == MESSAGE_ID)["phase"] = phase
            event = next(e for e in profile["events"] if e["id"] == "send-query-0")
            # Synthetic operation atomically transmits and rewrites the local ID.
            event["add"].append(["message_id", "q0.message-id", 0])
            event["delete"].append(["message_id", "q0.message-id", 7])
            ir, graph = self.compile(profile)
            self.assertEqual(bool(check_semantics(ir, graph)["findings"]), violates)

    def test_boundary_is_bound_to_the_actual_query_not_another_zero_valued_query(self):
        profile = self.profile("monitor")
        next(f for f in profile["initial_facts"] if f[:2] == ["message_id", "q0.message-id"])[2] = 0
        profile["initial_facts"].append(["preparing_query", "q1", "c1"])
        event = next(e for e in profile["events"] if e["id"] == "send-query-0")
        event.update(id="send-query-1", guard={"fact": ["preparing_query", "q1", "c1"]},
                     add=[["sent_query", "q1", "c1"]], delete=[["preparing_query", "q1", "c1"]],
                     semantic_event={"name": "send_query", "arguments": {"message": "q1", "connection": "c1"}})
        ir, graph = self.compile(profile)
        finding = check_semantics(ir, graph)["findings"][0]
        self.assertEqual(set(finding["substitution"].values()), {"q1", "c1"})

    def test_configuration_constraint_checks_initial_and_reachable_states(self):
        profile = self.profile("monitor")
        decision = next(r for r in profile["requirement_semantics"] if r["unit_id"] == MESSAGE_ID)
        # Synthetic alternative interpretation to exercise the generic state checker;
        # this is not asserted as the RFC's chosen reading.
        decision["kind"] = "configuration"
        profile["initial_facts"].append(["preparing_query", "q0", "c0"])
        ir, graph = self.compile(profile)
        self.assertTrue(graph["states"][0]["violations"])
        report = check_semantics(ir, graph)
        self.assertTrue(report["findings"])
        self.assertEqual(report["findings"][0]["trace"], [])
        self.assertEqual(report["findings"][0]["kind"], "configuration")

    def test_disabled_boundary_and_partial_graph_cannot_claim_property_exercised(self):
        profile = self.profile()
        next(e for e in profile["events"] if e["id"] == "send-query-0")["guard"] = False
        ir, graph = self.compile(profile)
        report = check_semantics(ir, graph)
        self.assertTrue(report["unexercised"])
        self.assertFalse(any(r["status"] == "pass" for r in report["constraints"]))
        self.assertEqual(check_semantics(ir, explore(ir, max_states=1))["status"], "incomplete")

    def test_changed_interpretation_is_detected_by_source_preservation(self):
        profile = self.profile()
        ir, _ = self.compile(profile)
        ir["semantic_constraints"][0]["predicate"] = True
        self.assertEqual(check_lowering(ir, Contracts(profile, self.packet, self.graph))["status"], "failed")

    @unittest.skipUnless(shutil.which("maude"), "Maude needed for S4 integration")
    def test_s4_receives_the_same_boundary_property_and_source_correlated_counterexample(self):
        for role, expected in (("normative", "verified"), ("monitor", "counterexample")):
            ir, graph = self.compile(self.profile(role))
            module, mapping = emit(ir, graph)
            with tempfile.TemporaryDirectory() as temp:
                path = Path(temp) / "model.maude"
                path.write_text(module)
                verification = verify(path, mapping)
            self.assertEqual(verification["status"], expected)
            if role == "monitor":
                rows = [r for r in verification["checks"] if r["id"] != "safety" and r["status"] == "counterexample"]
                self.assertTrue(rows)
                self.assertTrue(rows[0]["substitution"])
                tasks = feedback(ir, verification, self.graph)["tasks"]
                self.assertTrue(any(t["substitution"] and t["sources"][0]["unit_id"] == MESSAGE_ID for t in tasks))

    def test_cli_keeps_ambiguous_candidates_in_semantics_artifact(self):
        profile = self.profile()
        decision = next(r for r in profile["requirement_semantics"] if r["unit_id"] == MESSAGE_ID)
        decision.update(status="ambiguous", candidates=[{"kind": "step"}, {"kind": "trace"}])
        with tempfile.TemporaryDirectory() as temp:
            path, output = Path(temp) / "profile.json", Path(temp) / "out"
            path.write_text(json.dumps(profile))
            self.assertEqual(run_s3_s4.main([str(self.input_path), "--graph", str(self.graph_path),
                "--contract-profile", str(path), "--s3-only", "--output-dir", str(output)]), 1)
            artifact = json.loads((output / "semantics.json").read_text())
            self.assertEqual(artifact["unresolved"][0]["details"]["status"], "ambiguous")
            self.assertFalse((output / "transitions.json").exists())


if __name__ == "__main__":
    unittest.main()
