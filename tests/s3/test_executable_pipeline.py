"""Source-derived integration and adversarial regressions for S3 -> S4."""

import sys as _sys
from pathlib import Path as _Path
_TEST_ROOT = _Path(__file__).resolve().parents[2]
for _folder in ("src", "src/requirement-extraction", "src/retrieval", "src/rfc-preprocessor", "src/s3", "evaluation/s3", "src/formal-synthesis", "scripts"):
    _sys.path.insert(0, str(_TEST_ROOT / _folder))

import copy
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
for folder in ("src", "src/s3", "evaluation/s3", "src/formal-synthesis", "scripts"):
    sys.path.insert(0, str(ROOT / folder))

from structured_input import load_structured
from executable_contracts import Contracts, load_graph
from executable_composition import lower, join_bindings, instantiate_join
from finite_execution import explore
from finite_maude import emit, verify
from rfc9250_contract_profile import make_profile, QUEUE, FAILURE
from verification_feedback import feedback
import run_s3_s4


class ExecutablePipelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.input_path = ROOT / "tests/fixtures/s2/rfc9250-reviewed-stability-2.json"
        cls.graph_path = ROOT / "tests/fixtures/document-graphs/rfc9250-depth1.json"
        cls.packet = load_structured(cls.input_path, graph_path=cls.graph_path)
        cls.graph = load_graph(cls.input_path, cls.packet, cls.graph_path)
        cls.profile = make_profile(cls.packet)
        cls.ir = lower(cls.packet, cls.profile, cls.graph)
        cls.transitions = explore(cls.ir)

    def test_source_scope_and_instance_correlation_survive_lowering(self):
        self.assertTrue(self.ir["transition_ready"])
        self.assertEqual(len(self.ir["coverage"]), 2)
        self.assertEqual(len(self.ir["out_of_scope"]), 4)
        self.assertEqual(self.ir["source_input"], self.packet)
        self.assertEqual(len(self.ir["joins"]), 2)
        self.assertTrue(all(d["status"] == "resolved_under_profile" for d in self.ir["dependencies"]))
        self.assertTrue(all(d["retrieval"] and d["evidence"] for d in self.ir["dependencies"]))

    def test_typed_substitution_does_not_equate_same_named_objects(self):
        contracts = Contracts(self.profile, self.packet, self.graph)
        tx = next(j for j in self.ir["joins"] if j["type"] == "Transaction")
        self.assertTrue(instantiate_join(self.packet, contracts, tx,
                        {tx["left"]: "t0", tx["right"]: "t0"}))
        self.assertFalse(instantiate_join(self.packet, contracts, tx,
                         {tx["left"]: "t0", tx["right"]: "t2"}))
        with self.assertRaisesRegex(ValueError, "type"):
            instantiate_join(self.packet, contracts, tx, {tx["left"]: "c0", tx["right"]: "t0"})
        conn = next(j for j in self.ir["joins"] if j["type"] == "Connection")
        with self.assertRaisesRegex(ValueError, "incompatible"):
            join_bindings(self.packet, contracts, tx["left"], conn["right"])

    def test_unresolved_contract_drives_retrieval_and_blocks_s4(self):
        profile = copy.deepcopy(self.profile)
        profile["definitions"] = [d for d in profile["definitions"] if d["source_call"] != "abandon"]
        ir = lower(self.packet, profile, self.graph)
        self.assertFalse(ir["transition_ready"])
        dependency = next(d for d in ir["dependencies"] if d["symbol"] == "abandon")
        self.assertEqual(dependency["status"], "blocked")
        self.assertTrue(dependency["retrieval"])
        with self.assertRaisesRegex(ValueError, "dependencies"):
            explore(ir)
        profile["definitions"].append(copy.deepcopy(next(
            d for d in self.profile["definitions"] if d["source_call"] == "abandon")))
        self.assertTrue(lower(self.packet, profile, self.graph)["transition_ready"])

    def test_ambiguous_contract_is_not_arbitrarily_selected(self):
        profile = copy.deepcopy(self.profile)
        extra = copy.deepcopy(next(d for d in profile["definitions"] if d["source_call"] == "abandon"))
        extra["id"] += ".other"
        profile["definitions"].append(extra)
        ir = lower(self.packet, profile, self.graph)
        self.assertFalse(ir["transition_ready"])
        self.assertTrue(any(d.get("reason") == "ambiguous_contract" for d in ir["dependencies"]))

    def test_evidence_hash_literals_and_guard_types_are_checked(self):
        profile = copy.deepcopy(self.profile)
        profile["source_s2_sha256"] = "invalid"
        with self.assertRaisesRegex(ValueError, "snapshot"):
            lower(self.packet, profile, self.graph)
        profile = copy.deepcopy(self.profile)
        profile["definitions"][0]["evidence"][0]["quote"] = "made up evidence"
        with self.assertRaisesRegex(ValueError, "citation"):
            lower(self.packet, profile, self.graph)
        profile = copy.deepcopy(self.profile)
        next(d for d in profile["definitions"] if d["source_call"] == "reply")[
            "fixed_arguments"]["response_code"] = "NOERROR"
        self.assertFalse(lower(self.packet, profile, self.graph)["transition_ready"])
        profile = copy.deepcopy(self.profile)
        profile["events"][0]["guard"] = "true"
        with self.assertRaisesRegex(ValueError, "Boolean"):
            lower(self.packet, profile, self.graph)

    def test_only_after_never_creates_process_duty(self):
        operations = {r["id"]: r for r in self.ir["operations"]}
        process = {k for k, op in operations.items() if op["contract"] == "doq.process"}
        self.assertTrue(process)
        from executable_composition import actions
        self.assertFalse(any(actions(d["task"]) & process for d in self.ir["obligations"]))
        for key in process:
            self.assertFalse(operations[key]["duty_origins"])

    def test_environment_expressions_are_grounded_before_execution(self):
        profile = copy.deepcopy(self.profile)
        profile["events"][0]["add"][0][-1] = {"field": ["t0", "connection"]}
        profile["events"][0]["guard"] = {"eq": [{"field": ["t0", "connection"]}, "c0"]}
        ir = lower(self.packet, profile, self.graph)
        self.assertEqual(ir["environment"][0]["add"][0][-1], "c0")
        self.assertTrue(explore(ir)["complete"])

    def test_history_cannot_be_erased_and_triggers_retain_occurrence_identity(self):
        profile = copy.deepcopy(self.profile)
        next(d for d in profile["definitions"] if d["source_call"] == "abandon")[
            "delete"].append(["handshake", "server0", "c0"])
        with self.assertRaisesRegex(ValueError, "history"):
            lower(self.packet, profile, self.graph)
        activations = [a for s in self.transitions["states"] for a in s["activations"]]
        self.assertTrue(any(a["occurrence"] == "observation:failure-0" for a in activations))
        self.assertTrue(all(a["substitution"] for a in activations))

    def test_foreign_endpoint_completion_does_not_enable_processing(self):
        exercised = False
        for edge in self.transitions["edges"]:
            if edge.get("contract") != "doq.process":
                continue
            exercised = True
            facts = self.transitions["states"][edge["from"]]["facts"]
            self.assertIn(["handshake", "server0", "c0"], facts)
        self.assertTrue(exercised, "temporal property must not pass vacuously")
        self.assertTrue(any(["handshake", "server1", "c0"] in s["facts"]
                            and ["handshake", "server0", "c0"] not in s["facts"]
                            for s in self.transitions["states"]))

    def test_forall_is_per_transaction_and_other_connection_is_untouched(self):
        for state in self.transitions["states"]:
            self.assertIn(["active", "t2"], state["facts"])
            self.assertNotIn(["abandoned", "t2"], state["facts"])
        abandoning = [e for e in self.transitions["edges"] if e.get("contract") == "doq.abandon"]
        self.assertTrue(abandoning)
        for edge in abandoning:
            before = self.transitions["states"][edge["from"]]["facts"]
            after = self.transitions["states"][edge["to"]]["facts"]
            added = [f for f in after if f not in before and f[0] == "abandoned"]
            self.assertEqual(len(added), 1)

    def test_abandonment_does_not_erase_prior_handling_obligation(self):
        ir = lower(self.packet, make_profile(self.packet, "early_failure"), self.graph)
        graph = explore(ir)
        queue_ids = {d["id"] for d in ir["obligations"] if d["source"]["unit_id"] == QUEUE}
        self.assertTrue(any(
            ["abandoned", "t0"] in state["facts"] and any(
                d["id"] in queue_ids and d["status"] == "pending" for d in state["obligations"])
            for state in graph["states"]))

    def test_incomplete_exploration_and_changed_ir_cannot_claim_verification(self):
        partial = explore(self.ir, max_states=2)
        self.assertFalse(partial["complete"])
        with self.assertRaisesRegex(ValueError, "exhaustive"):
            emit(self.ir, partial)
        changed = copy.deepcopy(self.ir)
        changed["operations"].pop()
        with self.assertRaisesRegex(ValueError, "different"):
            emit(changed, self.transitions)

    def test_all_six_requirements_do_not_silently_fall_back(self):
        profile = copy.deepcopy(self.profile)
        profile["unit_ids"] = [u["semantic_unit_id"] for u in self.packet["units"]]
        ir = lower(self.packet, profile, self.graph)
        self.assertFalse(ir["transition_ready"])
        self.assertTrue(ir["blockers"])
        self.assertFalse(ir["out_of_scope"])

    def run_maude(self, ir):
        graph = explore(ir)
        module, mapping = emit(ir, graph)
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp) / "model.maude"
            target.write_text(module)
            return verify(target, mapping, timeout=30)

    @unittest.skipUnless(shutil.which("maude"), "Maude is required for integration checks")
    def test_maude_positive_scenario_and_temporal_mutation(self):
        self.assertEqual(self.run_maude(self.ir)["status"], "verified")
        mutant = copy.deepcopy(self.ir)
        mutant["profile"]["model_role"] = "monitor"
        for operation in mutant["operations"]:
            if operation["contract"] == "doq.process":
                operation["temporal_guards"] = []
        result = self.run_maude(mutant)
        self.assertEqual(result["status"], "counterexample")
        self.assertEqual(result["checks"][0]["status"], "counterexample")
        self.assertTrue(result["checks"][0]["trace"])

    @unittest.skipUnless(shutil.which("maude"), "Maude is required for integration checks")
    def test_maude_detects_missing_duty_action_early_failure_and_idle(self):
        mutant = copy.deepcopy(self.ir)
        mutant["operations"] = [o for o in mutant["operations"] if o["contract"] != "doq.abandon"]
        result = self.run_maude(mutant)
        self.assertEqual(result["status"], "counterexample")
        self.assertEqual(result["checks"][0]["status"], "pass")
        for scenario in ("early_failure", "idle"):
            ir = lower(self.packet, make_profile(self.packet, scenario), self.graph)
            result = self.run_maude(ir)
            self.assertEqual(result["status"], "counterexample")
            self.assertTrue(any(c["trace"] for c in result["checks"] if c["status"] != "pass"))
            tasks = feedback(ir, result, self.graph)["tasks"]
            self.assertTrue(tasks)
            self.assertTrue(all(t["sources"] and t["retrieval"] and t["substitution"] for t in tasks))
            self.assertTrue(all(t["status"] == "unresolved" for t in tasks))

    def test_cli_blocked_and_output_not_overwritten(self):
        with tempfile.TemporaryDirectory() as temp:
            profile = copy.deepcopy(self.profile)
            profile["definitions"] = []
            path = Path(temp) / "profile.json"
            path.write_text(json.dumps(profile))
            output = Path(temp) / "out"
            args = [str(self.input_path), "--contract-profile", str(path),
                    "--graph", str(self.graph_path), "--output-dir", str(output)]
            self.assertEqual(run_s3_s4.main(args), 1)
            self.assertEqual(json.loads((output / "report.json").read_text())["status"], "blocked")
            self.assertFalse((output / "model.maude").exists())
            with self.assertRaises(SystemExit):
                run_s3_s4.main(args)


if __name__ == "__main__":
    unittest.main()
