
import sys as _sys
from pathlib import Path as _Path
_TEST_ROOT = _Path(__file__).resolve().parents[2]
for _folder in ("src", "src/requirement-extraction", "src/retrieval", "src/rfc-preprocessor", "src/s3", "evaluation/s3", "src/formal-synthesis", "scripts"):
    _sys.path.insert(0, str(_TEST_ROOT / _folder))

import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_executable_pipeline import ROOT
from structured_input import load_structured
from executable_contracts import load_graph
from executable_composition import lower
from finite_execution import explore
from satisfaction_semantics import check_semantics
from rfc9250_contract_profile import MESSAGE_ID, QUEUE, FAILURE, PORT
from scoped_semantic_recovery import make_input, norm_sites, decomposition, audit, compile_probe
# 从新位置加载对应阶段的脚本。
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts/s3"))

import experiment_scoped_interpretation as runner


class ScopedSemanticRecoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.s2 = ROOT / "tests/fixtures/s2/rfc9250-reviewed-stability-2.json"
        cls.graph_path = ROOT / "tests/fixtures/document-graphs/rfc9250-depth1.json"
        cls.packet = load_structured(cls.s2, graph_path=cls.graph_path)
        cls.graph = load_graph(cls.s2, cls.packet, cls.graph_path)

    def proposal(self):
        rows = []
        for site in norm_sites(self.packet):
            uid = site["unit_id"]
            row = {"unit_id": uid, "path": site["path"], "status": "unresolved", "candidates": [],
                   "unresolved": ["Missing definitions for this fixture."]}
            if uid in {QUEUE, FAILURE, MESSAGE_ID}:
                source = next(u for u in self.packet["units"] if u["semantic_unit_id"] == uid)["evidence"][0]
                row.update(status="supported", unresolved=[], candidates=[{
                    "id": "fixture", "kind": "step" if uid == MESSAGE_ID else "trace",
                    "anchor": site["scope_sources"][-1] if uid == MESSAGE_ID else None,
                    "phase": "before" if uid == MESSAGE_ID else None,
                    "window": None if uid == MESSAGE_ID else "eventually_after_activation",
                    "runtime_bindings": site["runtime_bindings"],
                    "evidence": [{k: source[k] for k in ("source_id", "quote")}],
                    "rationale": "Test candidate, not a semantic ground truth.",
                    "assumptions": ["Finite completion and scheduling are explicitly conditional."]}])
            rows.append(row)
        return {"interpretations": rows}

    def check(self, proposal):
        return audit(proposal, self.packet, make_input(self.packet, "with_evidence"))

    def probe(self, proposal):
        return compile_probe(proposal, self.packet, make_input(self.packet, "with_evidence"), self.graph)

    def test_scopes_exclude_local_witness_but_references_retain_its_declaration(self):
        packet = copy.deepcopy(self.packet)
        supplied = make_input(packet, "with_evidence")
        site = next(s for s in supplied["norm_sites"] if s["unit_id"] == PORT)
        self.assertNotIn("u0b2", site["runtime_bindings"])
        self.assertTrue(any(r.get("declaration") == "u0b2" for r in supplied["reference_uses"]))
        self.assertNotIn("requirement_semantics", supplied)
        self.assertEqual(packet, self.packet)

    def test_original_choice_and_branch_scoped_gate_are_preserved(self):
        site = next(s for s in norm_sites(self.packet) if s["unit_id"] == QUEUE)
        plan = decomposition(self.packet, site)
        branches = plan["body"]["any"]
        self.assertEqual(len(branches), 3)
        gate = branches[0]["all"][1]
        self.assertEqual(gate["kind"], "step_gate")
        self.assertFalse(gate["implies_eventual_body"])
        self.assertFalse(gate["provides_behavior_capability"])
        self.assertNotIn("step_gate", json.dumps(branches[1:]))

    def test_rejects_local_binding_escape_unknown_anchor_and_missing_coverage(self):
        for defect in ("binding", "anchor", "coverage", "quote"):
            proposal = self.proposal()
            row = next(r for r in proposal["interpretations"] if r["unit_id"] == MESSAGE_ID)
            if defect == "binding":
                row["candidates"][0]["runtime_bindings"].append("u0b2")
            elif defect == "anchor":
                row["candidates"][0]["anchor"] = "/requirement/body/args/body"
            elif defect == "quote":
                row["candidates"][0]["evidence"][0]["quote"] = "invented evidence"
            else:
                proposal["interpretations"].pop()
            self.assertEqual(self.check(proposal)["status"], "failed")
            result = self.probe(proposal)
            if defect == "coverage":
                self.assertEqual(result["status"], "blocked_by_candidate_audit")
            else:
                self.assertEqual(result["status"], "conditional_compile_probed_with_rejections")
                self.assertNotIn(MESSAGE_ID, result["experimental_profile"]["unit_ids"])
                self.assertIn(QUEUE, result["experimental_profile"]["unit_ids"])
                rejected = next(d for d in result["experimental_profile"]["requirement_semantics"]
                                if d["unit_id"] == MESSAGE_ID)
                self.assertEqual(rejected["rejected_entry"], row)

    def test_same_unit_existential_witness_cannot_be_norm_parameter(self):
        proposal = self.proposal()
        row = next(r for r in proposal["interpretations"] if r["unit_id"] == PORT)
        candidate = copy.deepcopy(next(r for r in proposal["interpretations"] if r["unit_id"] == FAILURE)["candidates"][0])
        candidate["runtime_bindings"] = next(s for s in norm_sites(self.packet) if s["unit_id"] == PORT)["runtime_bindings"]
        candidate["runtime_bindings"].append("u0b2")
        row.update(status="supported", unresolved=[], candidates=[candidate])
        self.assertTrue(any("cannot escape" in e["reason"] for e in self.check(proposal)["errors"]))

    def test_ambiguous_candidates_survive_and_no_authored_fallback(self):
        proposal = self.proposal()
        row = next(r for r in proposal["interpretations"] if r["unit_id"] == MESSAGE_ID)
        row["status"] = "ambiguous"
        row["candidates"].append({**copy.deepcopy(row["candidates"][0]), "id": "after", "phase": "after"})
        original = copy.deepcopy(proposal)
        result = self.probe(proposal)
        profile = result["experimental_profile"]
        self.assertNotIn(MESSAGE_ID, profile["unit_ids"])
        decision = next(d for d in profile["requirement_semantics"] if d["unit_id"] == MESSAGE_ID)
        self.assertEqual(decision["status"], "ambiguous")
        self.assertEqual(decision["candidates"], row["candidates"])
        self.assertEqual(proposal, original)
        profile["unit_ids"] = [MESSAGE_ID]
        ir = lower(self.packet, profile, self.graph)
        self.assertFalse(ir["transition_ready"])
        self.assertEqual(ir["semantic_unresolved"][0]["details"]["status"], "ambiguous")
        row["candidates"][1]["phase"] = "before"
        self.assertEqual(self.check(proposal)["status"], "failed")

    def test_missing_interpretation_not_filled_from_builtin_profile(self):
        proposal = self.proposal()
        row = next(r for r in proposal["interpretations"] if r["unit_id"] == FAILURE)
        row.update(status="unresolved", candidates=[], unresolved=["Unknown temporal meaning."])
        result = self.probe(proposal)
        self.assertNotIn(FAILURE, result["experimental_profile"]["unit_ids"])
        self.assertFalse(next(r for r in result["unit_results"] if r["unit_id"] == FAILURE)["transition_ready"])

    def test_compiled_hypothesis_preserves_boundary_and_finds_bad_send(self):
        result = self.probe(self.proposal())
        profile = result["experimental_profile"]
        self.assertEqual(set(profile["unit_ids"]), {MESSAGE_ID, QUEUE, FAILURE})
        self.assertEqual(profile["candidate_provenance"]["semantic_correctness"], "not_assessed")
        profile["unit_ids"] = [MESSAGE_ID]
        profile["events"] = [e for e in profile["events"] if e["id"] in {"prepare-query-0", "send-query-0"}]
        for role, expected in (("normative", False), ("monitor", True)):
            profile["model_role"] = role
            ir = lower(self.packet, profile, self.graph)
            self.assertTrue(ir["transition_ready"])
            graph = explore(ir)
            self.assertEqual(bool(check_semantics(ir, graph)["findings"]), expected)
            self.assertTrue(any(e["id"] == "send-query-0" for e in graph["edges"]))

    def test_extra_reconstructed_body_is_rejected_not_silently_ignored(self):
        proposal = self.proposal()
        row = next(r for r in proposal["interpretations"] if r["unit_id"] == QUEUE)
        row["candidates"][0]["task"] = {"eventually": "process"}
        self.assertEqual(self.check(proposal)["status"], "failed")

    def test_prepare_defaults_to_current_protocol_without_model_call(self):
        with tempfile.TemporaryDirectory() as temp:
            args = [str(self.s2), "--graph", str(self.graph_path),
                    "--arm", "with_evidence", "--prepare-only", "--output-dir", temp + "/out"]
            with patch.object(runner, "load_llm_backend", side_effect=AssertionError("no model")):
                self.assertEqual(runner.main(args), 0)
            result = json.loads(Path(temp + "/out/experiment.json").read_text())
            self.assertEqual(result["experiment"], "scoped-semantic-recovery-v3")
            self.assertEqual(result["planned_calls"], 2)
            self.assertNotIn("criteria", result["inputs"]["with_evidence"])

    def test_compact_input_has_only_legal_boundary_handles_and_same_source(self):
        before = make_input(self.packet, "with_evidence")
        compact = make_input(self.packet, "with_evidence", "scoped-v3")
        self.assertEqual(before["units"], compact["units"])
        self.assertEqual(before["sources"], compact["sources"])
        self.assertNotIn("expression_index", compact)
        port = next(s for s in compact["norm_sites"] if s["unit_id"] == PORT)
        self.assertEqual(port["legal_step_anchors"], [])
        self.assertTrue(any(r["declaration"] == "u0b2" for r in compact["reference_uses"]))

    def test_malformed_status_and_kind_are_rejected_as_data(self):
        for field in ("status", "kind"):
            proposal = self.proposal()
            row = next(r for r in proposal["interpretations"] if r["unit_id"] == MESSAGE_ID)
            target = row if field == "status" else row["candidates"][0]
            target[field] = {"unexpected": "object"}
            self.assertEqual(self.check(proposal)["status"], "failed")


if __name__ == "__main__":
    unittest.main()
