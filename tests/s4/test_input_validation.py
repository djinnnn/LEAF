"""Admission, semantic-mutation and CLI controls for S4 A -> B."""
import copy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
for folder in ("src/s3", "src/formal-synthesis", "evaluation/s3", "scripts"):
    sys.path.insert(0, str(ROOT / folder))

from executable_composition import lower
from executable_contracts import load_graph, sha
from input_validation import validate_input, read_ir, InputIssue
from rfc9250_contract_profile import make_profile
from structured_input import load_structured
import run_s4


class S4InputTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = ROOT / "tests/fixtures/s2/rfc9250-reviewed-stability-2.json"
        graph_path = ROOT / "tests/fixtures/document-graphs/rfc9250-depth1.json"
        cls.packet = load_structured(source, graph_path=graph_path)
        cls.graph = load_graph(source, cls.packet, graph_path)
        cls.profile = make_profile(cls.packet, include_message_id=True)
        cls.ir = lower(cls.packet, cls.profile, cls.graph)

    def test_accepts_saved_ir_without_recompilation_exploration_or_maude(self):
        before = copy.deepcopy(self.ir)
        with patch("executable_composition.lower", side_effect=AssertionError("S3 rerun")), \
             patch("structured_input.load_structured", side_effect=AssertionError("S2 reload")), \
             patch("finite_execution.explore", side_effect=AssertionError("exploration")), \
             patch("finite_maude.emit", side_effect=AssertionError("generation")):
            result = validate_input(self.ir)
        self.assertEqual(result["status"], "input_validated", result)
        self.assertEqual(self.ir, before)
        self.assertEqual(result["input_summary"]["model_role"], "normative")
        self.assertEqual(result["generation_status"], "not_requested")
        self.assertEqual(result["input_summary"]["counts"]["objects"], len(self.profile["objects"]))

    def test_monitor_and_idle_are_preserved_without_selecting_a_mode(self):
        profile = make_profile(self.packet, "idle")
        profile["model_role"] = "monitor"
        ir = lower(self.packet, profile, self.graph)
        result = validate_input(ir)
        self.assertEqual(result["status"], "input_validated", result)
        self.assertEqual(result["input_summary"]["model_role"], "monitor")
        self.assertIs(result["input_summary"]["allow_idle"], True)

    def test_missing_execution_policy_never_gets_a_default(self):
        for key in ("model_role", "activation_policy", "allow_idle", "initial_facts", "history_facts"):
            with self.subTest(key=key):
                ir = copy.deepcopy(self.ir)
                del ir["profile"][key]
                ir["profile_sha256"] = sha(ir["profile"])
                result = validate_input(ir)
                self.assertEqual(result["status"], "blocked")
                self.assertEqual(result["issues"][0]["path"], "/profile/" + key)

    def test_unknown_version_and_non_ir_inputs_block(self):
        for value in (None, [], {}, {"representation": "finite_resource_contracts", "schema_version": 2},
                      {**self.ir, "schema_version": 3}, {**self.ir, "schema_version": True}):
            with self.subTest(value_type=type(value)):
                self.assertEqual(validate_input(value)["status"], "blocked")

    def test_snapshot_hashes_are_verified(self):
        for edit in (lambda ir: ir["profile"]["objects"].pop("t0"),
                     lambda ir: ir.update(source_s2_sha256="0" * 64)):
            ir = copy.deepcopy(self.ir)
            edit(ir)
            result = validate_input(ir)
            self.assertEqual(result["status"], "blocked")
            self.assertEqual(result["issues"][0]["code"], "snapshot_mismatch")

    def test_ready_flag_cannot_hide_blockers_or_unresolved_dependencies(self):
        for name in ("blockers", "semantic_unresolved", "dependencies"):
            ir = copy.deepcopy(self.ir)
            ir[name] = [{"status": "blocked", "symbol": "missing"}]
            self.assertEqual(validate_input(ir)["status"], "blocked", name)
        ir = copy.deepcopy(self.ir)
        ir["connectivity"]["gaps"] = [{"required": True, "kind": "missing_requirement"}]
        self.assertEqual(validate_input(ir)["status"], "blocked")

    def test_missing_dependency_records_and_forged_scope_indices_block(self):
        for key in ("dependencies", "nodes", "bindings"):
            with self.subTest(key=key):
                ir = copy.deepcopy(self.ir)
                target = ir if key == "dependencies" else ir["source_input"]
                target[key] = []
                self.assertEqual(validate_input(ir)["status"], "blocked")

    def test_cached_pass_cannot_hide_changed_guards_effects_enablement_or_events(self):
        def guard(ir):
            ir["operations"][0]["guard"] = False
        def effects(ir):
            ir["operations"][0]["add"] = []
        def enablement(ir):
            ir["operations"][0]["enablement"]["pending_requirements"] = []
        def event(ir):
            ir["environment"][0]["add"] = []
        def gate(ir):
            ir["temporal_constraints"] = []
        for edit in (guard, effects, enablement, event, gate):
            with self.subTest(mutation=edit.__name__):
                ir = copy.deepcopy(self.ir)
                edit(ir)
                self.assertEqual(ir["source_check"]["status"], "pass")
                self.assertEqual(validate_input(ir)["status"], "blocked")

    def test_bad_domains_duplicate_ids_and_dangling_references_block(self):
        def duplicate(ir):
            ir["operations"].append(copy.deepcopy(ir["operations"][0]))
        def reference(ir):
            ir["obligations"][0]["task"] = {"action": "missing-operation"}
        def fact(ir):
            ir["profile"]["initial_facts"].append(["active", "c0"])
            ir["profile_sha256"] = sha(ir["profile"])
        def empty_domain(ir):
            ir["profile"]["objects"] = {}
            ir["profile_sha256"] = sha(ir["profile"])
        for edit in (duplicate, reference, fact, empty_domain):
            with self.subTest(mutation=edit.__name__):
                ir = copy.deepcopy(self.ir)
                edit(ir)
                self.assertEqual(validate_input(ir)["status"], "blocked")

    def test_json_duplicate_keys_and_nan_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "input.json"
            for content in ('{"schema_version":2,"schema_version":3}', '{"x":NaN}', '{'):
                path.write_text(content)
                with self.assertRaises(InputIssue):
                    read_ir(path)

    def test_cli_saves_only_reports_and_does_not_modify_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, out = Path(tmp) / "ir.json", Path(tmp) / "result"
            path.write_text(json.dumps(self.ir))
            before = path.read_bytes()
            args = [str(path), "--run-kind", "test", "--output-dir", str(out),
                    "--expected-sha256", hashlib.sha256(before).hexdigest()]
            self.assertEqual(run_s4.main(args), 0)
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual({p.name for p in out.iterdir()}, {"input-check.json", "input-check.md"})
            report = json.loads((out / "input-check.json").read_text())
            self.assertEqual(report["input_file_sha256"], hashlib.sha256(before).hexdigest())
            self.assertEqual(report["run_kind"], "test")
            contents = (out / "input-check.json").read_bytes()
            with self.assertRaises(SystemExit):
                run_s4.main(args)
            self.assertEqual((out / "input-check.json").read_bytes(), contents)

    def test_cli_bad_json_and_wrong_pin_produce_blocked_reports(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "input.json"
            for i, content in enumerate(("not JSON", json.dumps(self.ir))):
                path.write_text(content)
                out = Path(tmp) / str(i)
                self.assertEqual(run_s4.main([str(path), "--run-kind", "test", "--output-dir", str(out),
                                             "--expected-sha256", "0" * 64]), 1)
                report = json.loads((out / "input-check.json").read_text())
                self.assertEqual(report["status"], "blocked")
                self.assertEqual(report["generation_status"], "not_requested")

    def test_run_category_paths_cannot_be_mixed(self):
        for category, path in (("experiment", ROOT / "artifacts/development/unit/s4"),
                               ("development", ROOT / "artifacts/experiments/unit/s4"),
                               ("test", ROOT / "artifacts/development/unit/s4"),
                               ("development", ROOT / "artifacts/development/unit")):
            with self.subTest(category=category), self.assertRaises(ValueError):
                run_s4.output_path(path, category)
        self.assertEqual(run_s4.output_path(ROOT / "artifacts/development/s4-input-unit-test/s4", "development"),
                         ROOT / "artifacts/development/s4-input-unit-test/s4")


if __name__ == "__main__":
    unittest.main()
