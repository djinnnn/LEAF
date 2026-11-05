"""Real reviewed S2 coverage and writable-field identity regressions."""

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

from test_executable_pipeline import ROOT
from structured_input import load_structured
from executable_contracts import Contracts, load_graph
from executable_composition import lower
from finite_execution import explore
from graph_checks import check_graph
from requirement_coverage import inventory
from rfc9250_contract_profile import make_profile, MESSAGE_ID, PORT, CANCEL, REGISTRATION, QUEUE
import run_s3_s4


class RequirementCoverageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.input_path = ROOT / "tests/fixtures/s2/rfc9250-reviewed-stability-2.json"
        cls.graph_path = ROOT / "tests/fixtures/document-graphs/rfc9250-depth1.json"
        cls.packet = load_structured(cls.input_path, graph_path=cls.graph_path)
        cls.graph = load_graph(cls.input_path, cls.packet, cls.graph_path)
        cls.profile = make_profile(cls.packet, include_message_id=True)
        cls.ir = lower(cls.packet, cls.profile, cls.graph)
        cls.transitions = explore(cls.ir)

    def test_inventory_accounts_for_all_six_without_treating_exclusions_as_success(self):
        packet_before = copy.deepcopy(self.packet)
        for extended, count in ((False, 2), (True, 3)):
            profile = make_profile(self.packet, include_message_id=extended)
            original = copy.deepcopy(profile)
            ir = lower(self.packet, profile, self.graph)
            result = inventory(self.packet, profile, self.graph, ir)
            self.assertEqual(result["summary"]["total"], 6)
            self.assertEqual(result["summary"]["by_status"]["selected_and_lowered"], count)
            rows = {r["unit_id"]: r for r in result["requirements"]}
            self.assertEqual(rows[REGISTRATION]["status"], "excluded_from_runtime_scope")
            for uid in (PORT, CANCEL):
                self.assertEqual(rows[uid]["status"], "blocked")
                self.assertEqual(rows[uid]["probe"], "isolated_lowering_only")
                self.assertTrue(rows[uid]["blockers"][0]["retrieval"])
                self.assertTrue(rows[uid]["needed"])
            self.assertEqual(profile, original)
        self.assertEqual(self.packet, packet_before)

    def test_actual_assignment_preserves_field_identity_and_other_query(self):
        self.assertTrue(self.ir["transition_ready"], self.ir["blockers"])
        self.assertEqual(self.ir["source_check"]["status"], "pass")
        self.assertEqual(check_graph(self.ir, self.transitions)["status"], "pass")
        assignments = [e for e in self.transitions["edges"] if e.get("contract") == "doq.set_message_id"]
        self.assertTrue(assignments)
        for edge in assignments:
            self.assertEqual(edge["delta"]["add"], [["message_id", "q0.message-id", 0]])
            self.assertEqual(edge["delta"]["delete"], [["message_id", "q0.message-id", 7]])
        for state in self.transitions["states"]:
            self.assertIn(["message_id", "q1.message-id", 7], state["facts"])
            self.assertNotIn(["message_id", "q1.message-id", 0], state["facts"])
            self.assertEqual(sum(f[:2] == ["message_id", "q0.message-id"] for f in state["facts"]), 1)
        duties = {d["id"]: d for d in self.ir["obligations"]}
        activated = [a for s in self.transitions["states"] for a in s["activations"]
                     if duties[a["obligation"]]["source"]["unit_id"] == MESSAGE_ID]
        self.assertTrue(activated)
        self.assertTrue(all(set(a["substitution"].values()) == {"q0", "c0"} for a in activated))

    def test_transmission_constraint_is_separate_from_the_environment_guard(self):
        sends = [e for e in self.transitions["edges"] if e["id"] == "send-query-0"]
        self.assertTrue(sends, "must exercise transmission")
        for edge in sends:
            self.assertIn(["message_id", "q0.message-id", 0], self.transitions["states"][edge["from"]]["facts"])
        # The event guard no longer encodes ID zero. The same candidate behavior
        # is filtered in normative mode and retained with violations in monitor mode.
        profile = copy.deepcopy(self.profile)
        profile["model_role"] = "monitor"
        ir = lower(self.packet, profile, self.graph)
        graph = explore(ir)
        self.assertEqual(ir["source_check"]["status"], "pass")
        self.assertTrue(any(e["id"] == "send-query-0" and
                            ["message_id", "q0.message-id", 7] in graph["states"][e["from"]]["facts"]
                            for e in graph["edges"]))

    def test_idempotent_assignment_does_not_create_an_eventual_duty(self):
        profile = copy.deepcopy(self.profile)
        next(f for f in profile["initial_facts"] if f[:2] == ["message_id", "q0.message-id"])[2] = 0
        ir = lower(self.packet, profile, self.graph)
        graph = explore(ir)
        assignments = [e for e in graph["edges"] if e.get("contract") == "doq.set_message_id"]
        self.assertTrue(assignments)
        self.assertTrue(all(e["delta"] == {"add": [], "delete": []} for e in assignments))
        self.assertFalse(graph["composition_findings"]["findings"])
        self.assertTrue(all(d["kind"] == "boundary_context" for d in ir["obligations"]
                            if d["source"]["unit_id"] == MESSAGE_ID))

    def test_missing_location_or_value_mode_blocks_instead_of_writing_a_scalar(self):
        for remove_location in (True, False):
            profile = copy.deepcopy(self.profile)
            if remove_location:
                profile["field_locations"] = []
            else:
                next(d for d in profile["definitions"] if d["source_call"] == "set").pop("argument_modes")
            ir = lower(self.packet, profile, self.graph)
            self.assertFalse(ir["transition_ready"])
            self.assertTrue(any(b.get("unit_id") == MESSAGE_ID and
                                b["kind"] == ("field_location" if remove_location else "field")
                                for b in ir["blockers"]))
            self.assertFalse(any(o["contract"] == "doq.set_message_id" for o in ir["operations"]))

    def test_aliased_locations_and_changed_literal_are_rejected(self):
        profile = copy.deepcopy(self.profile)
        profile["field_locations"][1]["location"] = profile["field_locations"][0]["location"]
        with self.assertRaisesRegex(ValueError, "distinct declared targets"):
            Contracts(profile, self.packet, self.graph)
        profile = copy.deepcopy(self.profile)
        next(d for d in profile["definitions"] if d["source_call"] == "set")["fixed_arguments"]["value"] = 1
        ir = lower(self.packet, profile, self.graph)
        self.assertFalse(ir["transition_ready"])
        self.assertTrue(any(b["kind"] == "literal" for b in ir["blockers"]))

    def test_early_failure_still_exposes_the_original_unfulfillable_duty(self):
        profile = make_profile(self.packet, "early_failure", include_message_id=True)
        ir = lower(self.packet, profile, self.graph)
        graph = explore(ir)
        self.assertTrue(graph["complete"])
        findings = graph["composition_findings"]["findings"]
        self.assertEqual({f["source"]["unit_id"] for f in findings}, {QUEUE})
        self.assertTrue(any(e.get("contract") == "doq.set_message_id" and
                            ["failed", "c0"] in graph["states"][e["from"]]["facts"]
                            for e in graph["edges"]))
        self.assertEqual(check_graph(ir, graph)["status"], "pass")

    def test_cli_saves_coverage_without_invoking_s4(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "out"
            code = run_s3_s4.main([str(self.input_path), "--graph", str(self.graph_path),
                                   "--include-message-id", "--s3-only", "--output-dir", str(output)])
            self.assertEqual(code, 0)
            result = json.loads((output / "coverage.json").read_text())
            self.assertEqual(result["summary"]["selected"], 3)
            self.assertFalse((output / "model.maude").exists())


if __name__ == "__main__":
    unittest.main()
