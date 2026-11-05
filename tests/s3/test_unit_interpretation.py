"""Offline checks for experimental controls and honest failure accounting."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
for folder in ("src", "src/s3", "evaluation/s3"):
    sys.path.insert(0, str(ROOT / folder))
from llm_backend import LLMBackendError, LLMResponse
from unit_interpretation import (LOCAL_FIELDS, audit, payload, execute, load_calls,
                                 metrics, blind_materials, grade_review, report, write_new)


def example():
    units = {}
    for uid in ("a", "b"):
        units[uid] = {"unit": {"semantic_unit_id": uid},
                      "nodes": [{"id": uid + "0", "kind": "call"}],
                      "bindings": [], "sources": [{"source_id": uid, "text": "original evidence"}]}
    return {"prompt": "interpret", "inputs": units, "operator_semantics": {},
            "schedule": [{"id": "request-01", "arm": "whole", "repeat": 1, "unit_ids": ["a", "b"]},
                         {"id": "request-02", "arm": "unit", "repeat": 1, "unit_ids": ["a"]},
                         {"id": "request-03", "arm": "unit", "repeat": 1, "unit_ids": ["b"]}]}


def output(ids):
    return {"interpretations": [{"unit_id": uid, "local": {k: "explanation" for k in LOCAL_FIELDS},
        "calls": [{"node_id": uid+"0", "meaning": "meaning", "role": "condition"}], "gaps": [],
        "basis": [{"node_ids": [uid+"0"], "source_id": uid, "quote": "original evidence"}]} for uid in ids]}


class InterpretationTests(unittest.TestCase):
    def test_scope_coverage_duplicates_and_evidence(self):
        plan = example()
        supplied = payload(plan, plan["schedule"][0])
        original = output(["a", "b"])
        self.assertTrue(audit(original, supplied)["passed"])
        for mutation in ("cross_scope", "missing_call", "duplicate_call", "invented_quote", "duplicate_unit", "empty_local"):
            proposal = deepcopy(original)
            row = proposal["interpretations"][0]
            if mutation == "cross_scope":
                row["basis"][0]["node_ids"] = ["b0"]
            elif mutation == "missing_call":
                row["calls"] = []
            elif mutation == "duplicate_call":
                row["calls"] *= 2
            elif mutation == "invented_quote":
                row["basis"][0]["quote"] = "unsupported evidence"
            elif mutation == "duplicate_unit":
                proposal["interpretations"].append(deepcopy(row))
            else:
                row["local"]["conditions"] = ""
            result = audit(proposal, supplied)
            self.assertFalse(result["passed"], mutation)
            self.assertNotIn("a", result["complete_units"], mutation)

    def test_arbitrary_malformed_json_shapes_do_not_crash(self):
        supplied = payload(example(), example()["schedule"][0])
        for value in ([], None, 2, {"interpretations": [None, [], {"unit_id": []}]},
                      {"interpretations": [{"unit_id": "a", "calls": [None]}]}):
            self.assertFalse(audit(value, supplied)["passed"])

    def test_payload_retains_ids_and_sources(self):
        plan = example()
        whole = payload(plan, plan["schedule"][0])
        single = payload(plan, plan["schedule"][1])
        self.assertEqual(whole["units"][0], single["units"][0])
        self.assertEqual(whole["operator_semantics"], single["operator_semantics"])

    def test_no_retry_continue_after_failure_and_count_invalid_length(self):
        class Backend:
            model = "offline-fake"
            attempts = 0

            def generate(self, messages):
                self.attempts += 1
                if self.attempts == 1:
                    raise LLMBackendError("redacted", details={"category": "connection_error"})
                if self.attempts == 2:
                    return LLMResponse(content="broken JSON"*100, model=self.model,
                                       metadata={"finish_reason": "length"})
                return LLMResponse(content=json.dumps(output(["b"])), model=self.model,
                                   metadata={"finish_reason": None, "usage": {"completion_tokens": 7}})

        plan, backend = example(), Backend()
        with tempfile.TemporaryDirectory() as folder:
            execute(plan, backend, Path(folder))
            calls = load_calls(Path(folder))
        self.assertEqual(backend.attempts, 3)
        self.assertEqual([c["status"] for c in calls], ["backend_error", "invalid_output", "valid"])
        result = metrics(plan, calls)
        self.assertEqual(result["whole"]["network_failures"], 1)
        self.assertEqual(result["unit"]["confirmed_truncations"], 1)
        self.assertEqual(result["unit"]["unknown_stop_reasons"], 1)
        self.assertEqual(result["unit"]["output_max_characters"], 1100)
        self.assertEqual(result["unit"]["accounting_rate"], .5)
        self.assertIsNone(result["maximum_output_reduction"])
        self.assertEqual(result["unit"]["tokens"]["completion_tokens"]["reporting_calls"], 1)

    def test_blind_artifacts_exclude_labels_and_review_is_pending(self):
        plan = example()
        # Rubric IDs use production-qualified names; adapt this small fixture.
        for old, new in (("a", "RFC9250:section-a:U1"), ("b", "RFC9250:section-b:U1")):
            plan["inputs"][new] = plan["inputs"].pop(old)
            for spec in plan["schedule"]:
                spec["unit_ids"] = [new if uid == old else uid for uid in spec["unit_ids"]]
        plan["rubric"] = {"units": [{"id": i, "checkpoints": ["meaning"], "required_gaps": []} for i in ("a", "b")]}
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            blind_materials(plan, [], directory)
            samples = json.loads((directory / "blind-review/samples.json").read_text())
            self.assertEqual(len(samples), 4)
            self.assertTrue(all(set(s) == {"sample_id", "unit_id", "interpretation"} for s in samples))
            key = json.loads((directory / "private-review-key.json").read_text())
            review = json.loads((directory / "blind-review/review-template.json").read_text())
            with self.assertRaises(ValueError):
                grade_review(plan, [], review, key)
            review.update(human_review=True, reviewer="test fixture only")
            for row in review["samples"]:
                row["checkpoints"] = [False]
            for row in review["comparisons"]:
                for group in row["repeat_groups"]:
                    group["key_semantics_consistent"] = True
            result = grade_review(plan, [], review, key)
            self.assertEqual(result["unit"]["checkpoint_rate"], 0)
            review["samples"][0]["checkpoints"] = [True]
            with self.assertRaises(ValueError):
                grade_review(plan, [], review, key)

    def test_shorter_incomplete_whole_response_cannot_pass_length_gate(self):
        plan = example()
        calls = []
        for spec in plan["schedule"]:
            calls.append({**spec, "status": "valid", "input_characters": 20,
                          "output_characters": 1000 if spec["arm"] == "whole" else 100,
                          "finish_reason": "stop", "elapsed_seconds": 1,
                          "audit": {"passed": True, "complete_units": spec["unit_ids"],
                                    "call_valid_units": spec["unit_ids"]}})
        self.assertAlmostEqual(metrics(plan, calls)["maximum_output_reduction"], .9)
        calls[0]["audit"]["passed"] = False
        calls[0]["audit"]["complete_units"] = ["a"]
        self.assertIsNone(metrics(plan, calls)["maximum_output_reduction"])
        calls[0]["audit"]["passed"] = True
        calls[0]["audit"]["complete_units"] = ["a", "b"]
        calls[0]["finish_reason"] = "content_filter"
        self.assertIsNone(metrics(plan, calls)["maximum_output_reduction"])

    def test_report_without_human_review_never_accepts_and_does_not_overwrite(self):
        plan = example()
        plan["rubric"] = {"units": []}
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            (directory / "calls").mkdir()
            write_new(directory / "experiment.json", plan)
            summary = report(directory, directory / "report")
            self.assertEqual(summary["decision"], "pending_human_review")
            self.assertEqual(summary["unit"]["accounting_rate"], 0)
            self.assertIsNone(summary["maximum_output_reduction"])
            with self.assertRaises(FileExistsError):
                report(directory, directory / "report")
            for spec in plan["schedule"]:
                write_new(directory / "calls" / f"{spec['id']}.json", {
                    **spec, "status": "invalid_output", "input_characters": 10,
                    "output_characters": 1, "finish_reason": "stop", "elapsed_seconds": 1})
            failed = report(directory, directory / "failed-report")
            self.assertEqual(failed["decision"], "not_accepted_pending_human_review")


if __name__ == "__main__":
    unittest.main()
