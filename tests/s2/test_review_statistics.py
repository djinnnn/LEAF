"""复核实验与分母口径的离线测试；模拟返回值不作为语义效果证据。"""

import sys as _sys
from pathlib import Path as _Path
_TEST_ROOT = _Path(__file__).resolve().parents[2]
for _folder in ("src", "src/requirement-extraction", "src/retrieval", "src/rfc-preprocessor", "src/s3", "src/formal-synthesis", "scripts"):
    _sys.path.insert(0, str(_TEST_ROOT / _folder))


import copy
import csv
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_structured_requirement_agent import FakeBackend, graph_fixture, output
from structured_requirement_agent import StructuredRequirementAgent
from retrieval_tools import GraphRetriever
from review_statistics import candidate_sha256, pipeline_review_rows, summarize_reviews

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
# 从新位置加载对应阶段的脚本。
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts/s2"))

import review_requirements as cli

PASS = {"decision": "pass", "issues": []}


class StatisticsTests(unittest.TestCase):
    def row(self, decision=None, reference=None, status="reviewed"):
        return {"decision": decision, "reference_decision": reference,
                "status": status, "eligible": decision == "pass"}

    def test_rates_distinguish_failed_unresolved_and_unlabelled(self):
        rows = [self.row("pass", "pass"), self.row("pass", "revise"),
                self.row("unresolved", "pass"), self.row("revise", "revise"),
                self.row(reference="pass", status="failed"),
                self.row("pass"), self.row(status="not_started")]
        s = summarize_reviews(rows)
        self.assertEqual(s["review_pass_rate"], {"numerator": 3, "denominator": 5, "value": 0.6})
        self.assertEqual(s["reference_exact_agreement"]["value"], 0.5)
        self.assertEqual(s["reference_false_accept_rate"]["value"], 0.5)
        self.assertEqual(s["reference_false_reject_rate"]["value"], 0.5)
        self.assertEqual(s["reference_pass_precision"]["value"], 0.5)
        self.assertEqual(s["reference_completion_rate"]["value"], 0.8)
        self.assertEqual(s["pass_rate_over_scheduled"]["denominator"], 7)

    def test_missing_labels_and_empty_denominators_are_null(self):
        self.assertIsNone(summarize_reviews([])["review_pass_rate"]["value"])
        s = summarize_reviews([self.row("pass")])
        self.assertIsNone(s["reference_exact_agreement"]["value"])
        self.assertIsNone(s["reference_pass_precision"]["value"])

    def test_resume_recomputes_rows_without_double_count_and_gate_is_separate(self):
        unit = output()["semantic_units"][0]
        unit["issues"] = [{"path": "/requirement", "kind": "source_ambiguity", "detail": "test"}]
        records = [{"anchor_id": "a", "status": "unresolved", "attempts": [
            {"index": 0, "extraction": {"semantic_units": [unit]}, "review": PASS}]}]
        rows = pipeline_review_rows(records)
        self.assertEqual(rows, pipeline_review_rows(copy.deepcopy(records)))
        self.assertEqual(summarize_reviews(rows)["review_pass_rate"]["value"], 1)
        self.assertEqual(summarize_reviews(rows)["eligible_rate"]["value"], 0)
        self.assertIsNone(rows[0]["reference_decision"])

    def test_candidate_hash_tracks_semantics_not_dict_key_order(self):
        a = output()["semantic_units"]
        b = [{k: a[0][k] for k in reversed(a[0])}]
        self.assertEqual(candidate_sha256(a), candidate_sha256(b))
        b = copy.deepcopy(a)
        b[0]["requirement"]["bindings"]["q"] = "response"
        self.assertNotEqual(candidate_sha256(a), candidate_sha256(b))


class ReviewCLITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.graph = graph_fixture()
        anchor = self.graph.anchors["RFC1:b:A1"]
        extraction = StructuredRequirementAgent(backend=FakeBackend([output()]),
            retriever=GraphRetriever(self.graph)).extract(anchor, trace=[])
        graph_path = self.root / "graph.json"
        graph_path.write_text("{}", encoding="utf-8")
        self.source = self.root / "source.json"
        self.source.write_text(json.dumps({"representation": "structured_requirement_reviewed",
            "source_graph": str(graph_path), "source_graph_sha256": cli.file_hash(graph_path),
            "requested_model": "fake", "schema_mode": "json_object", "review_prompt_sha256": "old",
            "anchor_runs": [{"anchor_id": anchor.id, "repeat": 1, "attempts": [
                {"index": 0, "extraction": extraction, "review": PASS}]}]}), encoding="utf-8")
        self.cases = self.root / "cases.json"
        self.cases.write_text(json.dumps({"source_s2_sha256": cli.file_hash(self.source),
            "annotation_origin": "test_reference", "cases": [{"anchor_id": anchor.id,
                "candidate_sha256": candidate_sha256(extraction["semantic_units"]),
                "expected_decision": "revise", "rationale": "REFERENCE_ONLY_DO_NOT_SEND"}]}),
                encoding="utf-8")
        self.config = self.root / "config.toml"
        self.config.write_text('provider="fake"\n', encoding="utf-8")
        self.destination = self.root / "review"
        self.args = [str(self.source), "--cases", str(self.cases), "--config", str(self.config),
                     "--output-dir", str(self.destination)]

    def run_cli(self, extra=(), responses=()):
        self.backend = FakeBackend(responses)
        self.backend.model, self.backend.schema_mode = "fake", "json_object"
        with patch.object(cli, "load_graph_json", return_value=self.graph), \
             patch.object(cli, "load_llm_backend", return_value=self.backend):
            return cli.main(self.args + list(extra))

    def result(self):
        return json.loads((self.destination / "results.json").read_text())

    def test_live_review_blind_to_labels_and_old_report_and_saves_csv(self):
        before = self.source.read_bytes()
        self.assertEqual(self.run_cli(responses=[PASS]), 0)
        request = json.loads(self.backend.requests[0][0][1].content)
        self.assertEqual(set(request), {"target", "candidate", "context_blocks"})
        self.assertNotIn("REFERENCE_ONLY_DO_NOT_SEND", json.dumps(request))
        self.assertEqual(self.result()["statistics"]["reference_false_accept_rate"]["value"], 1)
        with (self.destination / "summary.csv").open() as stream:
            summary = next(csv.DictReader(stream))
        self.assertEqual(summary["reference_false_accept_rate.value"], "1.0")
        self.assertEqual(self.source.read_bytes(), before)
        old = (self.destination / "results.json").read_bytes()
        with self.assertRaises(ValueError):
            self.run_cli(responses=[PASS])
        self.assertEqual((self.destination / "results.json").read_bytes(), old)

    def test_recorded_uses_no_model_and_cannot_fake_repetitions(self):
        with self.assertRaises(ValueError):
            self.run_cli(["--recorded", "--repeat", "2"])
        self.assertEqual(self.run_cli(["--recorded"]), 0)
        self.assertEqual(self.backend.requests, [])
        self.assertEqual(self.result()["request_metrics"], [])
        self.assertEqual(self.result()["review_prompt_sha256"], "old")

    def test_budget_failure_saves_pending_rows_and_does_not_count_rejection(self):
        self.assertEqual(self.run_cli(["--repeat", "3", "--max-requests", "1"], [PASS]), 1)
        p = self.result()
        self.assertEqual([r["status"] for r in p["reviews"]], ["reviewed", "failed", "not_started"])
        self.assertEqual(p["statistics"]["completed_reviews"], 1)
        self.assertEqual(p["statistics"]["review_pass_rate"]["value"], 1)
        self.assertEqual(p["statistics"]["completion_rate"]["denominator"], 3)
        self.assertEqual(len(self.backend.requests), 1)

    def test_interruption_is_saved_and_not_scored_as_incorrect(self):
        self.assertEqual(self.run_cli(responses=[KeyboardInterrupt()]), 1)
        self.assertEqual(self.result()["reviews"][0]["status"], "interrupted")
        self.assertIsNone(self.result()["statistics"]["reference_exact_agreement"]["value"])

    def test_source_and_candidate_hash_mismatch_stop_before_api(self):
        original = self.source.read_bytes()
        self.source.write_bytes(original + b"\n")
        with self.assertRaisesRegex(ValueError, "source result differs"):
            self.run_cli()
        self.assertEqual(self.backend.requests, [])
        self.source.write_bytes(original)
        cases = json.loads(self.cases.read_text())
        cases["cases"][0]["candidate_sha256"] = "wrong"
        self.cases.write_text(json.dumps(cases))
        with self.assertRaisesRegex(ValueError, "candidate hash differs"):
            self.run_cli()
        self.assertEqual(self.backend.requests, [])


if __name__ == "__main__":
    unittest.main()
