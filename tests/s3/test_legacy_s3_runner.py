"""Offline regression of the historical explicit-contract runner."""
import copy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
for folder in ("src", "src/s3", "evaluation/s3", "scripts"):
    sys.path.insert(0, str(ROOT / folder))

from llm_backend import LLMResponse
from structured_input import load_structured
from rfc9250_contract_profile import make_profile
sys.path.insert(0, str(ROOT / "scripts/s3"))
import run_s3_baseline as run_s3


class S3RunnerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.s2 = ROOT / "tests/fixtures/s2/rfc9250-reviewed-stability-2.json"
        cls.graph = ROOT / "tests/fixtures/document-graphs/rfc9250-depth1.json"
        cls.packet = load_structured(cls.s2, graph_path=cls.graph)
        cls.profile = make_profile(cls.packet)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.proposal = {
            "annotations": [{"node": n["id"], "category": "unresolved", "meaning": "Test unknown"}
                            for n in self.packet["nodes"] if n["kind"] == "call"],
            "links": [], "behaviors": [],
            "coverage": [{"unit_id": u["semantic_unit_id"], "disposition": "deferred",
                          "targets": [], "residual": "Explicit contracts needed"} for u in self.packet["units"]],
            "unresolved": ["Test candidates are not semantically approved."]}

    def save(self, name, data):
        p = self.base / name
        p.write_text(json.dumps(data))
        return p

    def saved_proposal(self, packet=None):
        return self.save("saved.json", {"status": "proposed", "input": packet or self.packet,
                                        "composition": {"proposal": self.proposal}})

    def run_cli(self, *args, name="out", s2=None):
        return run_s3.main([str(s2 or self.s2), "--graph", str(self.graph),
                            "--output-dir", str(self.base / name), *map(str, args)])

    def report(self, name="out"):
        return json.loads((self.base / name / "report.json").read_text())

    def test_prepare_accounts_for_upstream_failures_without_api_or_execution(self):
        payload = json.loads(self.s2.read_text())
        payload["status"] = "partial"
        payload["anchor_runs"].append({"anchor_id": "test-unaccepted", "repeat": 1, "status": "unresolved"})
        s2 = self.save("partial.json", payload)
        with patch.object(run_s3.propose_relations, "main") as propose, patch.object(run_s3.run_s3_s4, "main") as execute:
            self.assertEqual(self.run_cli("--prepare-only", s2=s2), 0)
            propose.assert_not_called()
            execute.assert_not_called()
        accounting = json.loads((self.base / "out/input-accounting.json").read_text())
        self.assertEqual(accounting["not_accepted_runs"][-1]["anchor_id"], "test-unaccepted")
        self.assertEqual(len(accounting["exported_unit_ids"]), len(self.packet["units"]))
        self.assertEqual(self.report()["status"], "prepared")

    def test_generated_proposal_reaches_execution_and_never_s4(self):
        profile = self.save("profile.json", self.profile)
        participants = [next(b["id"] for b in self.packet["bindings"] if b["unit_id"] == uid)
                        for uid in self.profile["unit_ids"]]
        self.proposal["links"] = [{"id": "test-link", "kind": "corresponds", "participants": participants,
            "status": "candidate", "scope": "Under the test profile", "meaning": "Unconfirmed correspondence",
            "evidence": []}]
        responses = [LLMResponse(content=json.dumps(x), model="fake") for x in
                     ({"links": [], "unresolved": ["test unknown"]}, self.proposal)]
        with patch.object(run_s3.propose_relations, "load_llm_backend") as factory, \
             patch.object(run_s3.run_s3_s4, "verify") as verify, patch.object(run_s3.run_s3_s4, "emit") as emit:
            factory.return_value._api_key = None
            factory.return_value.generate.side_effect = responses
            code = self.run_cli("--config", "fake.toml", "--contract-profile", profile)
            self.assertIn(code, (0, 2))
            self.assertEqual(factory.return_value.generate.call_count, 2)
            verify.assert_not_called()
            emit.assert_not_called()
        self.assertTrue((self.base / "out/execution/transitions.json").exists())
        self.assertEqual(self.report()["s4_status"], "not_requested")
        compiled = json.loads((self.base / "out/execution/composition.json").read_text())
        self.assertEqual(compiled["source_input"], self.packet)
        self.assertEqual(compiled["relation_feedback"][0]["proposal_id"], "test-link")
        self.assertTrue(any(g.get("proposal_id") == "test-link" for g in compiled["connectivity"]["gaps"]))
        self.assertEqual(self.report()["steps"]["proposal"]["status"], "proposed")

    def test_no_profile_retains_candidate_and_reports_every_unit_as_unresolved(self):
        proposal = self.saved_proposal()
        before = proposal.read_bytes()
        with patch.object(run_s3.propose_relations, "main") as model, patch.object(run_s3.run_s3_s4, "main") as execute:
            self.assertEqual(self.run_cli("--proposal", proposal), 1)
            model.assert_not_called()
            execute.assert_not_called()
        self.assertEqual(self.report()["status"], "blocked")
        gaps = json.loads((self.base / "out/contract-gaps.json").read_text())
        self.assertEqual(len(gaps["requirements"]), len(self.packet["units"]))
        self.assertEqual(proposal.read_bytes(), before)
        self.assertEqual(json.loads((self.base / "out/proposal.json").read_text())["composition"]["proposal"], self.proposal)

    def test_reuse_with_matching_profile_needs_no_api(self):
        proposal = self.saved_proposal()
        profile = self.save("profile.json", self.profile)
        before = hashlib.sha256(profile.read_bytes()).hexdigest()
        with patch.object(run_s3.propose_relations, "main") as model:
            self.assertIn(self.run_cli("--proposal", proposal, "--contract-profile", profile, "--max-states", 2), (1, 2))
            model.assert_not_called()
        self.assertEqual(self.report()["status"], "incomplete")
        self.assertEqual(self.report()["steps"]["proposal"]["status"], "reused")
        self.assertEqual(hashlib.sha256(profile.read_bytes()).hexdigest(), before)

    def test_wrong_profile_is_rejected_before_model_calls(self):
        profile = copy.deepcopy(self.profile)
        profile["source_s2_sha256"] = "wrong-input"
        with patch.object(run_s3.propose_relations, "main") as model:
            self.assertEqual(self.run_cli("--config", "fake.toml", "--contract-profile", self.save("profile.json", profile)), 1)
            model.assert_not_called()
        self.assertEqual(self.report()["failed_at"], "contracts")

    def test_subset_proposal_cannot_silently_drop_full_input_requirements(self):
        packet = copy.deepcopy(self.packet)
        packet["units"] = packet["units"][:1]
        with patch.object(run_s3.run_s3_s4, "main") as execute:
            self.assertEqual(self.run_cli("--proposal", self.saved_proposal(packet)), 1)
            execute.assert_not_called()
        self.assertEqual(self.report()["failed_at"], "proposal")

    def test_ambiguous_contract_blocks_transitions_and_preserves_candidates(self):
        profile = copy.deepcopy(self.profile)
        extra = copy.deepcopy(next(d for d in profile["definitions"] if d["source_call"] == "abandon"))
        extra["id"] += ".alternative"
        profile["definitions"].append(extra)
        self.assertEqual(self.run_cli("--proposal", self.saved_proposal(),
                                     "--contract-profile", self.save("profile.json", profile)), 1)
        self.assertEqual(self.report()["status"], "blocked")
        ir = json.loads((self.base / "out/execution/composition.json").read_text())
        self.assertEqual(ir["profile"]["definitions"], profile["definitions"])
        self.assertTrue(any(d.get("reason") == "ambiguous_contract" for d in ir["dependencies"]))
        self.assertFalse((self.base / "out/execution/transitions.json").exists())

    def test_failed_model_stage_does_not_execute_or_discard_report(self):
        with patch.object(run_s3.propose_relations, "main", return_value=1), patch.object(run_s3.run_s3_s4, "main") as execute:
            self.assertEqual(self.run_cli("--config", "fake.toml"), 1)
            execute.assert_not_called()
        self.assertEqual(self.report()["steps"]["proposal"]["status"], "failed")

    def test_existing_output_is_never_overwritten(self):
        out = self.base / "out"
        out.mkdir()
        marker = out / "report.json"
        marker.write_text("existing")
        with self.assertRaises(SystemExit):
            self.run_cli("--prepare-only")
        self.assertEqual(marker.read_text(), "existing")


if __name__ == "__main__":
    unittest.main()
