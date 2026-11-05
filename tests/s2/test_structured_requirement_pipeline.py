"""有界反馈与交付门槛的离线测试；模拟判断不构成语义准确率证据。"""

import sys as _sys
from pathlib import Path as _Path
_TEST_ROOT = _Path(__file__).resolve().parents[2]
for _folder in ("src", "src/requirement-extraction", "src/retrieval", "src/rfc-preprocessor", "src/s3", "src/formal-synthesis", "scripts"):
    _sys.path.insert(0, str(_TEST_ROOT / _folder))


import copy
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_structured_requirement_agent import FakeBackend, SOURCE, graph_fixture, output, tool_response

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import run_s2
from extraction_support import ExtractionAgentError
from llm_backend import LLMBackendError, LLMResponse
from retrieval_tools import GraphRetriever
from structured_requirement_agent import StructuredRequirementAgent
from structured_requirement_pipeline import (REVIEW_PROMPT_PATH, StructuredRequirementPipeline,
                                            StructuredRequirementReviewer)


PASS = {"decision": "pass", "issues": []}


def review(decision="revise"):
    return {"decision": decision, "issues": [{
        "target_path": "/semantic_units/0/requirement",
        "evidence": [{"source_id": "RFC1:b", "quote": SOURCE}],
        "problem": "Synthetic counterexample: verify the target's participant binding.",
    }]}


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.graph = graph_fixture()
        self.anchor = self.graph.anchors["RFC1:b:A1"]
        self.retriever = GraphRetriever(self.graph)

    def pipeline(self, responses, **kwargs):
        self.backend = FakeBackend(responses)
        return StructuredRequirementPipeline(backend=self.backend, retriever=self.retriever, **kwargs)

    def test_format_feedback_keeps_invalid_response_and_returns_full_candidate(self):
        backend = FakeBackend(["not JSON", output()])
        agent = StructuredRequirementAgent(backend=backend, retriever=self.retriever, max_validation_retries=2)
        trace = []
        result = agent.extract(self.anchor, trace=trace)
        self.assertEqual(trace[0]["content"], "not JSON")
        self.assertEqual(trace[0]["status"], "invalid")
        self.assertIn("validation_error", json.loads(backend.requests[1][0][-1].content))
        self.assertEqual(result["semantic_units"][0]["requirement"], output()["semantic_units"][0]["requirement"])

    def test_format_budget_and_total_round_budget_both_apply(self):
        for retries, rounds, count, error in ((1, 12, 2, ValueError), (2, 1, 1, ExtractionAgentError)):
            with self.subTest(retries=retries, rounds=rounds):
                backend = FakeBackend(["bad"] * 3)
                agent = StructuredRequirementAgent(backend=backend, retriever=self.retriever,
                                                  max_validation_retries=retries, max_rounds=rounds)
                with self.assertRaises(error):
                    agent.extract(self.anchor, trace=[])
                self.assertEqual(len(backend.requests), count)

    def test_semantic_repair_gets_report_but_recheck_does_not(self):
        pipeline = self.pipeline([output(), review(), output(), PASS])
        record = {}
        units = pipeline.run(self.anchor, record=record)
        self.assertEqual(record["status"], "accepted")
        self.assertEqual(len(record["attempts"]), 2)
        self.assertEqual(len(units), 1)
        repair_input = json.loads(self.backend.requests[2][0][1].content)
        self.assertEqual(repair_input["repair_request"]["review"], review())
        recheck_input = json.loads(self.backend.requests[3][0][1].content)
        self.assertNotIn("repair_request", recheck_input)
        self.assertNotIn("review", recheck_input)
        self.assertEqual(len(self.backend.requests[3][0]), 2)

    def test_no_infinite_semantic_repair(self):
        pipeline = self.pipeline([output(), review(), output(), review()], max_repairs=1)
        record = {}
        self.assertEqual(pipeline.run(self.anchor, record=record), [])
        self.assertEqual(record["status"], "needs_revision")
        self.assertEqual(len(record["attempts"]), 2)

    def test_repair_history_survives_resume_but_is_not_sent_to_reviewer(self):
        # 首轮意见和下一轮意见可能冲突；不替模型裁决，只保证修正时能看见前因。
        pipeline = self.pipeline([output(), review(), output(), review(),
                                  LLMBackendError("synthetic interruption")])
        record = {}
        with self.assertRaises(LLMBackendError):
            pipeline.run(self.anchor, record=record)
        first_input = json.loads(self.backend.requests[2][0][1].content)["repair_request"]
        self.assertEqual(first_input["history"], [])
        expected = json.loads(self.backend.requests[4][0][1].content)["repair_request"]
        self.assertEqual(expected["history"], [
            {"candidate": first_input["candidate"], "review": first_input["review"]}])
        resumed = self.pipeline([output(), PASS])
        resumed.run(self.anchor, record=record, resume=True)
        actual = json.loads(self.backend.requests[0][0][1].content)["repair_request"]
        self.assertEqual(actual, expected)
        review_input = json.loads(self.backend.requests[1][0][1].content)
        self.assertNotIn("repair_request", review_input)
        self.assertNotIn("history", review_input)
        self.assertEqual(record["status"], "accepted")

    def test_unresolved_does_not_trigger_speculative_repair(self):
        pipeline = self.pipeline([output(), review("unresolved")])
        record = {}
        self.assertEqual(pipeline.run(self.anchor, record=record), [])
        self.assertEqual(record["status"], "unresolved")
        self.assertEqual(len(self.backend.requests), 2)

    def test_empty_or_issue_bearing_candidate_cannot_be_exported(self):
        with_issue = output()
        with_issue["semantic_units"][0]["issues"] = [{
            "path": "/requirement", "kind": "source_ambiguity", "detail": "Synthetic open issue."}]
        for payload in ({"semantic_units": []}, with_issue):
            with self.subTest(payload=payload):
                pipeline = self.pipeline([payload, PASS])
                record = {}
                self.assertEqual(pipeline.run(self.anchor, record=record), [])
                self.assertEqual(record["status"], "unresolved")

    def test_invalid_review_evidence_requires_feedback(self):
        bad = review()
        bad["issues"][0]["evidence"][0]["source_id"] = "unread"
        pipeline = self.pipeline([output(), bad, PASS])
        record = {}
        pipeline.run(self.anchor, record=record)
        self.assertEqual(record["attempts"][0]["review_trace"][0]["status"], "invalid")
        self.assertEqual(record["status"], "accepted")

    def test_reviewer_rejects_wrong_provenance_before_backend(self):
        extractor = StructuredRequirementAgent(backend=FakeBackend([output()]), retriever=self.retriever)
        units = extractor.extract(self.anchor, trace=[])["semantic_units"]
        units[0]["provenance"]["anchor_id"] = "other"
        backend = FakeBackend([])
        reviewer = StructuredRequirementReviewer(backend=backend, retriever=self.retriever)
        with self.assertRaisesRegex(ValueError, "identity or provenance"):
            reviewer.review(self.anchor, units, trace=[])
        self.assertEqual(backend.requests, [])

    def test_review_loads_calibration_contract_and_hashes_exact_prompt(self):
        # 仅检查新版指令进入真实请求、哈希对应实际文本；模拟 pass 不证明模型理解了指令。
        extractor = StructuredRequirementAgent(backend=FakeBackend([output()]), retriever=self.retriever)
        units = extractor.extract(self.anchor, trace=[])["semantic_units"]
        backend = FakeBackend([PASS])
        reviewer = StructuredRequirementReviewer(backend=backend, retriever=self.retriever)
        reviewer.review(self.anchor, units, trace=[])
        prompt = REVIEW_PROMPT_PATH.read_text(encoding="utf-8").strip()
        self.assertEqual(backend.requests[0][0][0].content, prompt)
        self.assertEqual(reviewer.prompt_sha256, hashlib.sha256(prompt.encode("utf-8")).hexdigest())
        # 三项约束必须一起传入，避免加强漏检检查时丢失“不增加执行顺序”的边界。
        for clause in ("check call names as well", "Trace object identity across conditions",
                       "Keep identity and order complaints separate"):
            self.assertIn(clause, prompt)

    def test_review_before_repair_sources_are_available_and_checked(self):
        pipeline = self.pipeline([
            output(), tool_response("get_block", {"block_id": "RFC1:c"}), review(),
            output(), PASS])
        record = {}
        pipeline.run(self.anchor, record=record)
        repair_input = json.loads(self.backend.requests[3][0][1].content)
        self.assertEqual(repair_input["context_blocks"][0]["id"], "RFC1:c")
        self.assertEqual(record["status"], "accepted")

    def test_checkpoint_contains_candidate_before_review_failure(self):
        pipeline = self.pipeline([output(), LLMBackendError("fake failure")])
        snapshots = []
        record = {}
        with self.assertRaises(LLMBackendError):
            pipeline.run(self.anchor, record=record, checkpoint=lambda: snapshots.append(copy.deepcopy(record)))
        self.assertEqual(snapshots[-1]["attempts"][0]["stage"], "review")
        self.assertIn("extraction", snapshots[-1]["attempts"][0])

    def test_experiment_budget_stops_before_call(self):
        backend = run_s2.MeasuredBackend(FakeBackend([output()]), 1)
        backend.generate([])
        with self.assertRaises(LLMBackendError):
            backend.generate([])
        self.assertEqual(len(backend.metrics), 1)

    def test_finish_reason_preserved_in_metrics_and_both_stage_traces(self):
        retrieval = replace(tool_response("get_block", {"block_id": "RFC1:c"}),
                            metadata={"finish_reason": "tool_calls"})
        responses = [
            retrieval,
            LLMResponse("incomplete JSON", "fake", metadata={"finish_reason": "length"}),
            LLMResponse(json.dumps(output()), "fake", metadata={"finish_reason": "stop"}),
            LLMResponse("incomplete report", "fake", metadata={"finish_reason": "length"}),
            LLMResponse(json.dumps(PASS), "fake"),
        ]
        backend = run_s2.MeasuredBackend(FakeBackend(responses), 10)
        pipeline = StructuredRequirementPipeline(backend=backend, retriever=self.retriever)
        record = {}
        pipeline.run(self.anchor, record=record)
        self.assertEqual(record["status"], "accepted")
        attempt = record["attempts"][0]
        self.assertEqual([r["finish_reason"] for r in attempt["extraction_trace"]],
                         ["tool_calls", "length", "stop"])
        self.assertEqual([r["finish_reason"] for r in attempt["review_trace"]],
                         ["length", None])
        self.assertEqual([r["finish_reason"] for r in backend.metrics],
                         ["tool_calls", "length", "stop", "length", None])
        self.assertEqual(attempt["extraction_trace"][1]["status"], "invalid")
        self.assertEqual(attempt["review_trace"][0]["status"], "invalid")
        self.assertIsNone(json.loads(json.dumps(record))["attempts"][0]["review_trace"][-1]["finish_reason"])

    def test_backend_failure_has_no_invented_finish_reason(self):
        for responses, stage in (([LLMBackendError("offline failure")], "extraction_trace"),
                                 ([output(), LLMBackendError("offline failure")], "review_trace")):
            with self.subTest(stage=stage):
                backend = run_s2.MeasuredBackend(FakeBackend(responses), 10)
                pipeline = StructuredRequirementPipeline(backend=backend, retriever=self.retriever)
                record = {}
                with self.assertRaises(LLMBackendError):
                    pipeline.run(self.anchor, record=record)
                self.assertEqual(backend.metrics[-1]["status"], "failed")
                self.assertIsNone(backend.metrics[-1]["finish_reason"])
                self.assertIsNone(record["attempts"][0][stage][-1]["finish_reason"])

    def test_cli_repeat_gate_and_no_overwrite(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            graph = path / "graph.json"
            graph.write_text("{}", encoding="utf-8")
            config = path / "config.toml"
            config.write_text('provider="fake"\n', encoding="utf-8")
            destination = path / "result.json"
            backend = FakeBackend([output(), PASS, output(), review("unresolved")])
            backend.model, backend.schema_mode = "fake", "json_object"
            backend.thinking, backend.reasoning_effort = "enabled", "high"
            args = [str(graph), "--document-id", "RFC1", "--anchor-id", self.anchor.id,
                    "--config", str(config), "--repeat", "2", "--output", str(destination)]
            with patch.object(run_s2, "load_graph_json", return_value=self.graph), \
                 patch.object(run_s2, "load_llm_backend", return_value=backend):
                self.assertEqual(run_s2.main(args), 1)
                before = destination.read_bytes()
                self.assertEqual(run_s2.main(args), 1)
                self.assertEqual(destination.read_bytes(), before)
            result = json.loads(before)
            self.assertEqual(result["max_requests"], 1000)
            self.assertEqual((result["thinking"], result["reasoning_effort"]), ("enabled", "high"))
            self.assertEqual(result["semantic_units"], [])
            self.assertEqual(result["statistics"]["accepted_runs"], 1)
            self.assertEqual(result["review_statistics"]["completed_reviews"], 2)
            self.assertEqual(result["review_statistics"]["review_pass_rate"]["value"], 0.5)
            self.assertIsNone(result["review_statistics"]["reference_exact_agreement"]["value"])

    def test_env_parser_reads_only_selected_key_without_execution(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True):
            path = Path(directory) / "env"
            path.write_text('OTHER=$(not-executed)\nexport SAMPLE_KEY="dummy=value"\n', encoding="utf-8")
            run_s2.load_selected_env(path, "SAMPLE_KEY")
            self.assertEqual(os.environ["SAMPLE_KEY"], "dummy=value")
            self.assertNotIn("OTHER", os.environ)

    def test_cli_exports_one_version_only_after_all_repeats_accept(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            graph, config, destination = path / "graph.json", path / "config.toml", path / "result.json"
            graph.write_text("{}", encoding="utf-8")
            config.write_text('provider="fake"\n', encoding="utf-8")
            second = output()
            second["semantic_units"][0]["requirement"]["body"]["args"]["body"]["name"] = "transmit"
            backend = FakeBackend([output(), PASS, second, PASS])
            backend.model, backend.schema_mode = "fake", "json_object"
            with patch.object(run_s2, "load_graph_json", return_value=self.graph), \
                 patch.object(run_s2, "load_llm_backend", return_value=backend):
                code = run_s2.main([
                    str(graph), "--document-id", "RFC1", "--anchor-id", self.anchor.id,
                    "--config", str(config), "--repeat", "2", "--output", str(destination)])
            result = json.loads(destination.read_text())
            self.assertEqual(code, 0)
            self.assertEqual(len(result["semantic_units"]), 1)
            self.assertEqual(result["semantic_units"][0]["requirement"],
                             second["semantic_units"][0]["requirement"])
            self.assertEqual(len(result["anchor_runs"]), 2)

    def test_cli_all_selects_target_document_in_candidate_order(self):
        # 同段落的第二个规范词仍是独立任务；其他文档的 anchor 不进入全量。
        second = replace(self.anchor, id="RFC1:b:A2",
                         start_offset=SOURCE.rindex("MUST"),
                         end_offset=SOURCE.rindex("MUST") + 4)
        self.graph.anchors[second.id] = second
        foreign_block = replace(self.graph.blocks["RFC1:b"], id="RFC2:b", document_id="RFC2")
        self.graph.blocks[foreign_block.id] = foreign_block
        foreign = replace(self.anchor, id="RFC2:b:A1", block_id=foreign_block.id)
        self.graph.anchors[foreign.id] = foreign
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            graph, config, destination = path / "graph.json", path / "config.toml", path / "result.json"
            graph.write_text("{}", encoding="utf-8")
            config.write_text('provider="fake"\n', encoding="utf-8")
            backend = FakeBackend([output(), PASS, output(), PASS])
            backend.model, backend.schema_mode = "fake", "json_object"
            with patch.object(run_s2, "load_graph_json", return_value=self.graph), \
                 patch.object(run_s2, "load_llm_backend", return_value=backend):
                code = run_s2.main([
                    str(graph), "--document-id", "RFC1", "--all",
                    "--config", str(config), "--output", str(destination)])
            result = json.loads(destination.read_text())
            expected = [self.anchor.id, second.id]
            self.assertEqual(code, 0)
            self.assertEqual(result["requested_anchor_ids"], expected)
            self.assertEqual([r["anchor_id"] for r in result["anchor_runs"]], expected)
            self.assertEqual([u["provenance"]["anchor_id"] for u in result["semantic_units"]], expected)
            self.assertEqual(len(backend.requests), 4)

    def test_cli_requires_exactly_one_selection_mode(self):
        for selection in ([], ["--all", "--anchor-id", self.anchor.id]):
            with self.subTest(selection=selection), \
                 patch.object(run_s2, "load_graph_json") as loader:
                with self.assertRaises(SystemExit) as error:
                    run_s2.main(["unused.json", "--output", "unused-result.json", *selection])
                self.assertEqual(error.exception.code, 2)
                loader.assert_not_called()

    def test_cli_all_with_no_candidates_stops_before_backend_and_output(self):
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "result.json"
            with patch.object(run_s2, "load_graph_json", return_value=self.graph), \
                 patch.object(run_s2, "load_llm_backend") as backend:
                code = run_s2.main([
                    "unused.json", "--document-id", "RFC-missing", "--all",
                    "--output", str(destination)])
            self.assertEqual(code, 1)
            backend.assert_not_called()
            self.assertFalse(destination.exists())

    def test_resume_review_reuses_extraction_and_keeps_trace(self):
        pipeline = self.pipeline([output(), LLMBackendError("fake failure")])
        record = {}
        with self.assertRaises(LLMBackendError):
            pipeline.run(self.anchor, record=record)
        extracted = copy.deepcopy(record["attempts"][0]["extraction"])
        record.update(status="failed", error_type="LLMBackendError")
        resumed = self.pipeline([PASS])
        units = resumed.run(self.anchor, record=record, resume=True)
        self.assertEqual(record["status"], "accepted")
        self.assertEqual(record["attempts"][0]["extraction"], extracted)
        self.assertEqual(units, extracted["semantic_units"])
        self.assertEqual(len(self.backend.requests), 1)
        self.assertEqual(len(record["attempts"][0]["review_trace"]), 2)
        self.assertEqual(record["resume_history"][0]["error_type"], "LLMBackendError")
        self.assertNotIn("error_type", record)

    def test_resume_extraction_reuses_read_context(self):
        pipeline = self.pipeline([
            tool_response("get_block", {"block_id": "RFC1:c"}), LLMBackendError("fake failure")])
        record = {}
        with self.assertRaises(LLMBackendError):
            pipeline.run(self.anchor, record=record)
        resumed = self.pipeline([output(), PASS])
        resumed.run(self.anchor, record=record, resume=True)
        request = json.loads(self.backend.requests[0][0][1].content)
        self.assertEqual(request["context_blocks"][0]["id"], "RFC1:c")
        self.assertEqual(record["status"], "accepted")
        self.assertEqual(len(record["attempts"]), 1)
        self.assertEqual(len(record["attempts"][0]["extraction_trace"]), 3)

    def test_resume_repair_preserves_feedback_and_repair_budget(self):
        pipeline = self.pipeline([output(), review(), LLMBackendError("fake failure")], max_repairs=1)
        record = {}
        with self.assertRaises(LLMBackendError):
            pipeline.run(self.anchor, record=record)
        resumed = self.pipeline([output(), review()], max_repairs=1)
        resumed.run(self.anchor, record=record, resume=True)
        request = json.loads(self.backend.requests[0][0][1].content)
        self.assertEqual(request["repair_request"]["review"], review())
        self.assertEqual(record["status"], "needs_revision")
        self.assertEqual(len(record["attempts"]), 2)
        self.assertEqual(len(self.backend.requests), 2)

    def test_resume_after_review_checkpoint_needs_no_new_request(self):
        pipeline = self.pipeline([output(), PASS])
        snapshots = []
        record = {}
        pipeline.run(self.anchor, record=record, checkpoint=lambda: snapshots.append(copy.deepcopy(record)))
        checkpoint = next(r for r in snapshots if r["status"] == "running"
                          and r["attempts"][-1].get("stage") == "reviewed")
        resumed = self.pipeline([])
        resumed.run(self.anchor, record=checkpoint, resume=True)
        self.assertEqual(checkpoint["status"], "accepted")
        self.assertEqual(self.backend.requests, [])

    def test_cli_resume_skips_completed_repeat_and_counts_old_requests(self):
        # 第一轮已接受，第二轮在复核时遇到后端故障；续跑只需一次复核请求。
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            graph, config = path / "graph.json", path / "config.toml"
            old, new = path / "old.json", path / "new.json"
            graph.write_text("{}", encoding="utf-8")
            config.write_text('provider="fake"\n', encoding="utf-8")
            backend = FakeBackend([output(), PASS, output(), LLMBackendError("fake failure")])
            backend.model, backend.schema_mode = "fake", "json_object"
            args = [str(graph), "--document-id", "RFC1", "--all", "--repeat", "2",
                    "--max-requests", "5", "--config", str(config)]
            with patch.object(run_s2, "load_graph_json", return_value=self.graph), \
                 patch.object(run_s2, "load_llm_backend", return_value=backend):
                self.assertEqual(run_s2.main([*args, "--output", str(old)]), 1)
            before = old.read_bytes()
            backend = FakeBackend([PASS])
            backend.model, backend.schema_mode = "fake", "json_object"
            with patch.object(run_s2, "load_graph_json", return_value=self.graph), \
                 patch.object(run_s2, "load_llm_backend", return_value=backend):
                self.assertEqual(run_s2.main(
                    [*args, "--resume", str(old), "--output", str(new)]), 0)
            result = json.loads(new.read_text())
            self.assertEqual(old.read_bytes(), before)
            self.assertEqual(result["statistics"]["api_requests"], 5)
            self.assertEqual(result["statistics"]["accepted_runs"], 2)
            self.assertEqual(len(result["anchor_runs"]), 2)
            self.assertEqual(len(result["semantic_units"]), 1)
            self.assertEqual(len(backend.requests), 1)
            self.assertEqual(result["request_metrics"][:4], json.loads(before)["request_metrics"])

    def test_resume_rejects_changed_contract_or_exhausted_budget(self):
        # 续跑可以提高累计请求上限，但不能改变模型/语义契约或修正轮数后混用旧结果。
        current = dict(
            schema_version=2, stage="S2", representation="structured_requirement_reviewed",
            source_graph_sha256="graph", prompt_sha256="extract", review_prompt_sha256="review",
            schema_sha256="schema", requested_model="fake", schema_mode="json_object",
            requested_anchor_ids=[self.anchor.id], repeat=1, max_rounds=12, max_repairs=2,
            max_requests=3, started_at="original", anchor_runs=[], request_metrics=[])
        for key in ("source_graph_sha256", "prompt_sha256", "review_prompt_sha256",
                    "schema_sha256", "requested_model", "schema_mode", "requested_anchor_ids",
                    "repeat", "max_rounds", "max_repairs"):
            with self.subTest(key=key):
                previous = copy.deepcopy(current)
                previous[key] = "changed"
                with self.assertRaisesRegex(ValueError, "resume mismatch"):
                    run_s2.restore_checkpoint(previous, copy.deepcopy(current))
        previous = copy.deepcopy(current)
        previous["request_metrics"] = [{"index": i} for i in range(1, 4)]
        with self.assertRaisesRegex(ValueError, "budget exhausted"):
            run_s2.restore_checkpoint(previous, copy.deepcopy(current))
        raised_budget = dict(current, max_requests=4)
        run_s2.restore_checkpoint(previous, raised_budget)
        self.assertEqual(len(raised_budget["request_metrics"]), 3)

    def test_resume_rejects_duplicate_runs_and_false_accepted_status(self):
        current = dict(
            schema_version=2, stage="S2", representation="structured_requirement_reviewed",
            source_graph_sha256="graph", prompt_sha256="extract", review_prompt_sha256="review",
            schema_sha256="schema", requested_model="fake", schema_mode="json_object",
            requested_anchor_ids=[self.anchor.id], repeat=1, max_rounds=12, max_repairs=2,
            max_requests=10, started_at="original", anchor_runs=[], request_metrics=[])
        pipeline = self.pipeline([output(), review("unresolved")])
        record = {"repeat": 1}
        pipeline.run(self.anchor, record=record)
        for records in ([record, record], [dict(record, status="accepted")]):
            previous = dict(current, anchor_runs=records)
            with self.assertRaises(ValueError):
                run_s2.restore_checkpoint(previous, copy.deepcopy(current))


if __name__ == "__main__":
    unittest.main()
