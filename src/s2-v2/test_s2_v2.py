"""S2-v2 离线测试：模拟模型响应，不读取真实配置、不请求外部服务。"""

from __future__ import annotations

import copy
from dataclasses import replace
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


_ROOT = Path(__file__).resolve().parents[2]
for directory in (_ROOT / "src", _ROOT / "src/extract-agent", _ROOT / "src/rfc-preprocessor",
                  _ROOT / "scripts", _ROOT / "evaluation/scripts", Path(__file__).parent):
    sys.path.insert(0, str(directory))

import run_s2_v2
import compare_s2_versions
from compare_s2_versions import compare
from data_models import BCP14Anchor, BCP14Keyword, Block, BlockKind, DocumentGraph, Section
from extraction_agent import ExtractionAgent, ExtractionAgentError
from llm_backend import LLMBackendError, LLMResponse, LLMToolCall, OpenAICompatibleBackend
from requirement_agent import RequirementAgent
from requirement_output import parse_requirement_output
from retrieval_tools import GraphRetriever


def graph_fixture():
    text = "The client MUST send the query and MUST indicate FIN."
    block = Block("RFC1:b", "RFC1", "RFC1:s", BlockKind.PARAGRAPH, text, (1,))
    context = Block("RFC1:c", "RFC1", "RFC1:s", BlockKind.PARAGRAPH, "FIN ends sending, not receiving.", (2,))
    anchors = [BCP14Anchor("RFC1:b:A1", block.id, BCP14Keyword.MUST, 11, 15),
               BCP14Anchor("RFC1:b:A2", block.id, BCP14Keyword.MUST, 35, 39)]
    return DocumentGraph(sections={"RFC1:s": Section("RFC1:s", "RFC1", "Test", 1)},
                         blocks={block.id: block, context.id: context},
                         anchors={anchor.id: anchor for anchor in anchors})


def atom(text="The client indicates FIN on the selected stream."):
    return {"kind": "atom", "text": text}


def output(requirement=None, contexts=None):
    return {"semantic_units": [{"requirement": requirement if requirement is not None else atom(),
                                "semantic_review": {"rationale": [], "ambiguities": []},
                                "used_context_ids": contexts or []}]}


class FakeBackend:
    model = "fake"

    def __init__(self, responses):
        self.responses = iter(responses)
        self.requests = []

    def generate(self, messages, *, tools=(), response_schema=None):
        self.requests.append((list(messages), tools, response_schema))
        result = next(self.responses)
        if isinstance(result, BaseException):
            raise result
        if isinstance(result, LLMResponse):
            return result
        return LLMResponse(content=result if isinstance(result, str) else json.dumps(result), model=self.model)


class RequirementTests(unittest.TestCase):
    def extract(self, backend, *, max_rounds=8, trace=None):
        graph = graph_fixture()
        agent = RequirementAgent(backend=backend, retriever=GraphRetriever(graph), max_rounds=max_rounds)
        return agent.extract(graph.anchors["RFC1:b:A2"], trace=trace if trace is not None else [])

    def test_all_five_kinds_and_scope_preserved(self):
        # 此测试只证明解析器保留嵌套结构，不证明这棵树符合某条 RFC 的语义。
        node = {"kind": "if", "condition": "A non-replayable request arrives in early data.", "body": {
            "kind": "choice", "items": [
                {"kind": "sequence", "items": [atom("The server queues the request."),
                    {"kind": "if", "condition": "The handshake is complete.", "body": atom("The server processes it.")}]},
                {"kind": "all", "items": [atom("The server sends a refusal."), atom("The server includes its error code.")]},
            ]}}
        payload = output(node)
        self.assertEqual(parse_requirement_output(json.dumps(payload)), payload)
        self.assertEqual(parse_requirement_output('{"semantic_units":[]}'), {"semantic_units": []})

    def test_agent_preserves_tree_under_target_modality(self):
        # 规范词由目标 anchor 回填到 provenance。组装不得把规范强度分配到
        # 叶子，也不得因禁止或许可而改写 all/choice；语义正确性仍由证据复核。
        for keyword in (BCP14Keyword.MUST, BCP14Keyword.MUST_NOT, BCP14Keyword.MAY):
            for kind in ("all", "choice"):
                with self.subTest(keyword=keyword, kind=kind):
                    graph = graph_fixture()
                    original = graph.anchors["RFC1:b:A2"]
                    block = graph.blocks[original.block_id]
                    keyword_text = keyword.value.replace("_", " ")
                    text = (block.text[:original.start_offset] + keyword_text
                            + block.text[original.end_offset:])
                    graph.blocks[block.id] = replace(block, text=text)
                    anchor = replace(original, keyword=keyword,
                                     end_offset=original.start_offset + len(keyword_text))
                    graph.anchors[anchor.id] = anchor
                    node = {"kind": "if", "condition": "The condition holds.", "body": {
                        "kind": kind, "items": [atom("The client performs A."),
                                                atom("The client performs B.")]}}
                    backend = FakeBackend([output(node)])
                    agent = RequirementAgent(backend=backend, retriever=GraphRetriever(graph))
                    result = agent.extract(anchor, trace=[])
                    unit = result["semantic_units"][0]
                    self.assertEqual(unit["requirement"], node)
                    self.assertEqual(unit["provenance"]["normative_keyword"], keyword.value)

    def test_agent_preserves_unstructured_constraint_and_review(self):
        # 表达缺口复用 ambiguities：必要前提保留在完整 atom 内，程序不自动
        # 改写成 if 或 sequence，也不把“未结构化”误当作提取失败或空结果。
        payload = output(atom("The client processes the response only after verification completes."))
        review = payload["semantic_units"][0]["semantic_review"]
        review["ambiguities"] = [
            "Representation limitation: the necessary temporal prerequisite is retained "
            "in the atom; conditional applicability alone would change its meaning."]
        result = self.extract(FakeBackend([payload]))
        unit = result["semantic_units"][0]
        self.assertEqual(unit["requirement"], payload["semantic_units"][0]["requirement"])
        self.assertEqual(unit["semantic_review"], review)

    def test_invalid_trees_and_extra_fields(self):
        bad = [None, "text", {}, {"kind": "unknown"}, {"kind": "atom", "text": " "},
               {"kind": "atom", "text": "x", "subject": "client"},
               {"kind": "if", "condition": "", "body": atom()},
               {"kind": "if", "condition": "a", "body": atom(), "else": atom()},
               {"kind": "sequence", "items": [atom()]}, {"kind": "all", "items": [atom(), None]}]
        for node in bad:
            with self.subTest(node=node), self.assertRaises(ValueError):
                payload = output()
                payload["semantic_units"][0]["requirement"] = node
                parse_requirement_output(json.dumps(payload))
        for content in ('{"semantic_units":[],"semantic_units":[]}', '```json\n{}\n```', '{"x":NaN}'):
            with self.assertRaises(ValueError):
                parse_requirement_output(content)
        payload = output(contexts=["RFC1:c", "RFC1:c"])
        with self.assertRaises(ValueError):
            parse_requirement_output(json.dumps(payload))

    def test_input_marks_only_target_and_preserves_original_evidence(self):
        graph = graph_fixture()
        new, old = FakeBackend([output()]), FakeBackend([{"semantic_units": []}])
        result = self.extract(new)
        ExtractionAgent(backend=old, retriever=GraphRetriever(graph)).extract(graph.anchors["RFC1:b:A2"])
        # 新版仅增加阅读副本，第二个 MUST 被标记；原始证据与旧 Agent 一致。
        new_input = json.loads(new.requests[0][0][1].content)
        marked_text = new_input["target"].pop("marked_text")
        self.assertEqual(marked_text,
                         "The client MUST send the query and <target>MUST</target> indicate FIN.")
        self.assertEqual(new_input, json.loads(old.requests[0][0][1].content))
        self.assertEqual(graph.blocks["RFC1:b"].text,
                         "The client MUST send the query and MUST indicate FIN.")
        self.assertEqual(new.requests[0][1], old.requests[0][1])
        self.assertNotEqual(new.requests[0][2], old.requests[0][2])
        unit = result["semantic_units"][0]
        self.assertEqual(unit["semantic_unit_id"], "RFC1:b:A2:U1")
        self.assertEqual(unit["provenance"]["normative_keyword"], "MUST")
        self.assertNotIn("semantic_core", unit)

    def test_marking_handles_multicharacter_keywords_and_unicode_offsets(self):
        # 用非 ASCII 前缀验证偏移按字符计算，并逐一标记两个相同的多词规范词。
        text = "客户端 MUST NOT send A; it MUST NOT send B."
        graph = graph_fixture()
        graph.blocks["RFC1:b"] = replace(graph.blocks["RFC1:b"], text=text)
        for start in (text.index("MUST NOT"), text.rindex("MUST NOT")):
            with self.subTest(start=start):
                anchor = replace(graph.anchors["RFC1:b:A2"], keyword=BCP14Keyword.MUST_NOT,
                                 start_offset=start, end_offset=start + len("MUST NOT"))
                backend = FakeBackend([output()])
                RequirementAgent(backend=backend, retriever=GraphRetriever(graph)).extract(anchor, trace=[])
                target = json.loads(backend.requests[0][0][1].content)["target"]
                self.assertEqual(target["marked_text"],
                                 text[:start] + "<target>MUST NOT</target>" + text[anchor.end_offset:])
                self.assertEqual(target["block"]["text"], text)
                self.assertEqual(target["anchor"]["start_offset"], start)

    def test_invalid_target_span_fails_before_backend_call(self):
        # 缺失、越界、空区间或关键词不匹配时，不猜测目标，也不发出模型请求。
        graph = graph_fixture()
        for start, end in ((None, None), (-1, 3), (35, 999), (35, 35), (36, 40), (0, 4)):
            with self.subTest(start=start, end=end):
                anchor = replace(graph.anchors["RFC1:b:A2"], start_offset=start, end_offset=end)
                backend = FakeBackend([])
                agent = RequirementAgent(backend=backend, retriever=GraphRetriever(graph))
                with self.assertRaisesRegex(ValueError, "invalid target keyword span"):
                    agent.extract(anchor, trace=[])
                self.assertEqual(backend.requests, [])

    def test_context_retrieval_and_trace(self):
        call = LLMToolCall("call-1", "get_block", {"block_id": "RFC1:c"})
        backend = FakeBackend([LLMResponse(None, "fake", (call,)), output(contexts=["RFC1:c"])])
        trace = []
        result = self.extract(backend, trace=trace)
        self.assertEqual(result["rounds"], 2)
        self.assertEqual(result["tool_call_count"], 1)
        self.assertEqual(result["retrieved_context_ids"], ["RFC1:c"])
        self.assertEqual(trace[0]["tool_results"][0]["result"]["id"], "RFC1:c")
        self.assertEqual(backend.requests[1][0][-1].role, "tool")
        self.assertEqual(trace[-1]["status"], "validated")

    def test_unretrieved_context_is_rejected_with_raw_response_kept(self):
        trace = []
        with self.assertRaises(ExtractionAgentError):
            self.extract(FakeBackend([output(contexts=["invented"])]), trace=trace)
        self.assertIn("content", trace[0])

    def test_bad_tool_is_recoverable_but_repetition_and_limit_fail(self):
        bad = LLMToolCall("bad", "not_a_tool", {})
        trace = []
        self.extract(FakeBackend([LLMResponse(None, "fake", (bad,)), output()]), trace=trace)
        self.assertIn("error", trace[0]["tool_results"][0]["result"])
        call = LLMToolCall("first", "get_block", {"block_id": "RFC1:c"})
        repeated = LLMToolCall("second", "get_block", {"block_id": "RFC1:c"})
        with self.assertRaises(ExtractionAgentError):
            self.extract(FakeBackend([LLMResponse(None, "fake", (call,)), LLMResponse(None, "fake", (repeated,))]))
        with self.assertRaises(ExtractionAgentError):
            self.extract(FakeBackend([LLMResponse(None, "fake", (call,))]), max_rounds=1)

    def test_model_cannot_supply_provenance(self):
        payload = output()
        payload["semantic_units"][0]["provenance"] = {"anchor_id": "invented"}
        with self.assertRaises(ValueError):
            self.extract(FakeBackend([payload]))

    def test_cli_success_failure_empty_and_interrupt(self):
        cases = [([output(), {"semantic_units": []}], 0, "completed"),
                 (["bad JSON", output()], 1, "partial"),
                 ([LLMBackendError("private remote detail"), "bad JSON"], 1, "failed"),
                 ([output(), KeyboardInterrupt()], 130, "interrupted")]
        for responses, expected_code, status in cases:
            with self.subTest(status=status), tempfile.TemporaryDirectory() as directory:
                path = Path(directory)
                source, destination = path / "graph.json", path / "result.json"
                source.write_text("{}", encoding="utf-8")
                args = [str(source), "--document-id", "RFC1", "--all", "--config", "unused.toml", "--output", str(destination)]
                backend = FakeBackend(responses)
                with patch.object(run_s2_v2, "load_graph_json", return_value=graph_fixture()), \
                     patch.object(run_s2_v2, "load_llm_backend", return_value=backend):
                    self.assertEqual(run_s2_v2.main(args), expected_code)
                    saved = destination.read_text(encoding="utf-8")
                    result = json.loads(saved)
                    self.assertEqual(result["status"], status)
                    self.assertEqual(result["schema_version"], 2)
                    self.assertEqual(len(result["anchor_runs"]), 2)
                    self.assertNotIn("private remote detail", saved)
                    self.assertEqual(list(path.glob("*.tmp")), [])
                    self.assertEqual(run_s2_v2.main(args), 1)
                    self.assertEqual(destination.read_text(encoding="utf-8"), saved)

    def test_cli_invalid_selection_makes_no_backend(self):
        with tempfile.TemporaryDirectory() as directory:
            args = ["unused.json", "--document-id", "RFC1", "--anchor-id", "missing",
                    "--config", "unused.toml", "--output", str(Path(directory) / "out.json")]
            with patch.object(run_s2_v2, "load_graph_json", return_value=graph_fixture()), \
                 patch.object(run_s2_v2, "load_llm_backend") as backend:
                self.assertEqual(run_s2_v2.main(args), 1)
                backend.assert_not_called()

    def test_shared_backend_wire_modes(self):
        from io import BytesIO
        for mode in ("json_schema", "json_object"):
            sent = []

            def fake_urlopen(request, timeout):
                sent.append(json.loads(request.data))
                response = BytesIO(json.dumps({"model": "fake", "choices": [
                    {"message": {"content": json.dumps(output())}, "finish_reason": "stop"}]}).encode())
                response.headers = {}
                return response

            backend = OpenAICompatibleBackend(api_key="test-only", model="fake", base_url="https://example.invalid/v1", schema_mode=mode)
            with patch("llm_backend.urlopen", side_effect=fake_urlopen):
                result = self.extract(backend)
            self.assertEqual(result["rounds"], 1)
            self.assertEqual(sent[0]["response_format"]["type"], mode)
            self.assertEqual(len(sent[0]["tools"]), 6)


class ComparisonTests(unittest.TestCase):
    def artifacts(self):
        old = {"stage": "S2", "schema_version": 1, "document_id": "RFC1", "semantic_units": [],
               "anchor_runs": [{"anchor_id": "RFC1:b:A1", "model": "old", "rounds": 1, "tool_call_count": 0}],
               "failed_anchors": [{"anchor_id": "RFC1:b:A2"}]}
        new = {"stage": "S2", "schema_version": 2, "representation": "requirement_tree", "document_id": "RFC1",
               "semantic_units": [], "anchor_runs": [{"anchor_id": "RFC1:b:A1", "model": "new", "status": "success"}],
               "requested_anchor_ids": ["RFC1:b:A1", "RFC1:b:A2"]}
        return old, new

    def test_alignment_distinguishes_empty_failure_and_not_run(self):
        old, new = self.artifacts()
        report = compare(old, new, graph_fixture())
        self.assertEqual(report["summary"]["paired_success_count"], 1)
        self.assertEqual(report["summary"]["paired_model_mismatch_count"], 1)
        self.assertEqual(report["pairs"][0]["baseline"]["units"], [])
        self.assertEqual(report["pairs"][1]["baseline"]["status"], "failed")
        self.assertEqual(report["pairs"][1]["candidate"]["status"], "not_run")

    def test_unit_count_is_not_the_pairing_key(self):
        old, new = self.artifacts()
        provenance = {"anchor_id": "RFC1:b:A1", "source_block_id": "RFC1:b", "normative_keyword": "MUST"}
        old["semantic_units"] = [{"semantic_unit_id": "RFC1:b:A1:U1", "provenance": provenance, "semantic_core": {}}]
        new["semantic_units"] = [{"semantic_unit_id": f"RFC1:b:A1:U{i}", "provenance": provenance, "requirement": atom()}
                                 for i in (1, 2)]
        report = compare(old, new, graph_fixture())
        self.assertEqual(len(report["pairs"][0]["candidate"]["units"]), 2)
        self.assertEqual(report["summary"]["paired_success_count"], 1)
        self.assertNotIn("semantic_score", report)

    def test_invalid_alignment_and_metadata(self):
        old, new = self.artifacts()
        for ids in (["missing"], ["RFC1:b:A1", "RFC1:b:A1"]):
            with self.assertRaises(ValueError):
                compare(old, new, graph_fixture(), ids)
        new["document_id"] = "other"
        with self.assertRaises(ValueError):
            compare(old, new, graph_fixture())
        old, new = self.artifacts()
        old["anchor_runs"].append(copy.deepcopy(old["anchor_runs"][0]))
        with self.assertRaises(ValueError):
            compare(old, new, graph_fixture())

    def test_comparison_cli_no_overwrite_and_graph_hash(self):
        old, new = self.artifacts()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            paths = {name: path / f"{name}.json" for name in ("old", "new", "graph", "out")}
            paths["old"].write_text(json.dumps(old), encoding="utf-8")
            paths["new"].write_text(json.dumps(new), encoding="utf-8")
            paths["graph"].write_text("{}", encoding="utf-8")
            args = ["--baseline", str(paths["old"]), "--candidate", str(paths["new"]),
                    "--graph", str(paths["graph"]), "--output", str(paths["out"])]
            with patch.object(compare_s2_versions, "load_graph_json", return_value=graph_fixture()):
                self.assertEqual(compare_s2_versions.main(args), 0)
                saved = paths["out"].read_text()
                self.assertEqual(compare_s2_versions.main(args), 1)
                self.assertEqual(paths["out"].read_text(), saved)
                new["source_graph_sha256"] = "incorrect"
                paths["new"].write_text(json.dumps(new), encoding="utf-8")
                self.assertEqual(compare_s2_versions.main(args), 1)


if __name__ == "__main__":
    unittest.main()
