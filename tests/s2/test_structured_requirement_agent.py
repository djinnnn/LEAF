"""新 prompt 接入的离线测试；不读真实配置，不调用网络，不写实验产物。

模拟后端用于验证发送契约、工具循环、证据边界及确定性组装，不用于声称
真实模型能正确解析条件或选择检索工具。示例也不是 RFC 标准答案集。
"""

from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
_TEST_ROOT = _Path(__file__).resolve().parents[2]
for _folder in ("src", "src/requirement-extraction", "src/retrieval", "src/rfc-preprocessor", "src/s3", "src/formal-synthesis", "scripts"):
    _sys.path.insert(0, str(_TEST_ROOT / _folder))


import copy
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import re
import sys
import unittest
from unittest.mock import patch


_ROOT = Path(__file__).resolve().parents[2]
for directory in (_ROOT / "src", _ROOT / "src/retrieval",
                  _ROOT / "src/rfc-preprocessor", Path(__file__).parent):
    sys.path.insert(0, str(directory))

from data_models import (
    BCP14Anchor, BCP14Keyword, Block, BlockKind, DocumentGraph, Reference,
    ReferenceResolutionStatus, ReferenceTargetKind, Section,
)
from extraction_support import ExtractionAgentError
from llm_backend import LLMBackendError, LLMResponse, LLMToolCall
from retrieval_tools import GraphRetriever
from structured_requirement import STRUCTURED_OUTPUT_SCHEMA, parse_structured_output
from structured_requirement_agent import DEFAULT_PROMPT_PATH, StructuredRequirementAgent


SOURCE = "The client MUST send the query and MUST indicate FIN."
CONTEXT = "FIN ends sending, not receiving."


def graph_fixture():
    blocks = [
        Block("RFC1:b", "RFC1", "RFC1:s", BlockKind.PARAGRAPH, SOURCE, (1,)),
        Block("RFC1:c", "RFC1", "RFC1:s", BlockKind.PARAGRAPH, CONTEXT, (2,)),
        Block("RFC1:d", "RFC1", "RFC1:child", BlockKind.PARAGRAPH, "A child definition.", (1,)),
    ]
    anchor = BCP14Anchor("RFC1:b:A1", "RFC1:b", BCP14Keyword.MUST, 11, 15)
    reference = Reference(
        "RFC1:b:R1", "RFC1:b", "child",
        resolution_status=ReferenceResolutionStatus.RESOLVED,
        target_kind=ReferenceTargetKind.SECTION, target_document_id="RFC1",
        resolved_target_id="RFC1:child")
    return DocumentGraph(
        sections={"RFC1:s": Section("RFC1:s", "RFC1", "Test", 1),
                  "RFC1:child": Section("RFC1:child", "RFC1", "Child", 1, "RFC1:s")},
        blocks={block.id: block for block in blocks}, anchors={anchor.id: anchor},
        references={reference.id: reference})


def output():
    return {"semantic_units": [{
        "requirement": {
            "kind": "scope", "bindings": {"c": "client", "q": "query"}, "context": [],
            "body": {"kind": "op", "name": "norm", "args": {"body": {
                "kind": "call", "name": "send", "args": {
                    "agent": {"kind": "ref", "name": "c"},
                    "message": {"kind": "ref", "name": "q"}}}}}},
        "evidence": [{"path": "/requirement", "source_id": "RFC1:b", "quote": SOURCE}],
        "issues": [],
    }]}


def tool_response(name, arguments, call_id="call-1"):
    return LLMResponse(None, "fake", (LLMToolCall(call_id, name, arguments),))


class FakeBackend:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.requests = []

    def generate(self, messages, *, tools=(), response_schema=None):
        self.requests.append((list(messages), tools, response_schema))
        response = next(self.responses)
        if isinstance(response, BaseException):
            raise response
        if isinstance(response, LLMResponse):
            return response
        return LLMResponse(response if isinstance(response, str) else json.dumps(response), "fake")


class StructuredAgentTests(unittest.TestCase):
    def setUp(self):
        self.graph = graph_fixture()
        self.anchor = self.graph.anchors["RFC1:b:A1"]
        self.trace = []

    def extract(self, responses, *, max_rounds=8):
        self.backend = FakeBackend(responses)
        self.agent = StructuredRequirementAgent(
            backend=self.backend, retriever=GraphRetriever(self.graph), max_rounds=max_rounds)
        return self.agent.extract(self.anchor, trace=self.trace)

    def test_prompt_examples_follow_frozen_schema(self):
        prompt = DEFAULT_PROMPT_PATH.read_text(encoding="utf-8")
        examples = re.findall(r"```json\n(.*?)\n```", prompt, flags=re.S)
        self.assertEqual(len(examples), 2)
        sources = {"EX1:b": "When a query is sent, its ID MUST be zero.",
                   "EX2:b": "Processing a response MUST occur only after verification completes."}
        for example in examples:
            self.assertEqual(parse_structured_output(example, sources=sources), json.loads(example))

    def test_new_prompt_schema_tools_and_assembly(self):
        payload = output()
        original = copy.deepcopy(payload)
        result = self.extract([payload])
        messages, tools, schema = self.backend.requests[0]
        self.assertEqual(messages[0].content, DEFAULT_PROMPT_PATH.read_text(encoding="utf-8").strip())
        self.assertIs(schema, STRUCTURED_OUTPUT_SCHEMA)
        self.assertEqual({tool.name for tool in tools}, {
            "get_block", "get_neighbors", "get_structural_group", "get_section",
            "list_references", "read_reference"})
        self.assertEqual(self.agent.prompt_sha256, hashlib.sha256(messages[0].content.encode()).hexdigest())
        unit = result["semantic_units"][0]
        self.assertEqual(set(unit), {"semantic_unit_id", "provenance", "requirement", "evidence", "issues"})
        self.assertEqual(unit["semantic_unit_id"], "RFC1:b:A1:U1")
        self.assertEqual(unit["provenance"], {
            "anchor_id": self.anchor.id, "source_block_id": "RFC1:b",
            "source_section_id": "RFC1:s", "normative_keyword": "MUST", "used_context_ids": ()})
        self.assertEqual({key: unit[key] for key in original["semantic_units"][0]},
                         original["semantic_units"][0])
        self.assertEqual(payload, original)
        self.assertEqual((result["rounds"], result["tool_call_count"]), (1, 0))
        self.assertEqual(self.trace[-1]["status"], "validated")

    def test_target_marking_all_keywords_and_program_owned_modality(self):
        # 覆盖重复词、多词枚举和 Unicode 偏移；只测试组装不改写树，不判断树的词义。
        for keyword in BCP14Keyword:
            with self.subTest(keyword=keyword):
                word = keyword.value.replace("_", " ")
                text = f"客户端 {word} send A; it {word} send B."
                self.graph.blocks["RFC1:b"] = replace(self.graph.blocks["RFC1:b"], text=text)
                start = text.rindex(word)
                self.anchor = replace(self.anchor, keyword=keyword, start_offset=start, end_offset=start + len(word))
                payload = output()
                payload["semantic_units"][0]["evidence"][0]["quote"] = text
                result = self.extract([payload])
                target = json.loads(self.backend.requests[0][0][1].content)["target"]
                self.assertEqual(target["marked_text"],
                                 text[:start] + "<target>" + word + "</target>" + text[start + len(word):])
                self.assertEqual(target["block"]["text"], text)
                self.assertEqual(result["semantic_units"][0]["provenance"]["normative_keyword"], keyword.value)
                self.assertEqual(result["semantic_units"][0]["requirement"], payload["semantic_units"][0]["requirement"])

    def test_invalid_target_span_fails_before_request(self):
        for start, end in ((None, None), (True, 15), (-1, 15), (11, 999), (11, 11), (12, 16)):
            with self.subTest(start=start, end=end):
                self.anchor = replace(self.anchor, start_offset=start, end_offset=end)
                with self.assertRaisesRegex(ValueError, "invalid target keyword span"):
                    self.extract([])
                self.assertEqual(self.backend.requests, [])

    def test_retrieved_and_used_context_are_distinct(self):
        result = self.extract([tool_response("get_section", {"section_id": "RFC1:s"}), output()])
        self.assertEqual(result["retrieved_context_ids"], ["RFC1:c"])
        self.assertEqual(result["semantic_units"][0]["provenance"]["used_context_ids"], ())
        payload = output()
        payload["semantic_units"][0]["evidence"].append({
            "path": "/requirement", "source_id": "RFC1:c", "quote": CONTEXT})
        result = self.extract([
            tool_response("get_neighbors", {"block_id": "RFC1:b", "before": 0, "after": 1}), payload])
        self.assertEqual(result["semantic_units"][0]["provenance"]["used_context_ids"], ("RFC1:c",))
        self.assertEqual(result["rounds"], 2)
        self.assertEqual(result["tool_call_count"], 1)
        tool_message = self.backend.requests[1][0][-1]
        self.assertEqual((tool_message.role, tool_message.tool_call_id), ("tool", "call-1"))

    def test_unread_blocks_and_navigation_metadata_are_not_evidence(self):
        for source_id, quote in (("RFC1:d", "A child definition."), ("RFC1:child", "Child"),
                                 ("RFC1:c", CONTEXT)):
            with self.subTest(source_id=source_id):
                payload = output()
                payload["semantic_units"][0]["evidence"].append({
                    "path": "/requirement", "source_id": source_id, "quote": quote})
                # 没读工具时，图中真实存在也不能引用；读父节后子节仍只是导航。
                responses = [payload] if source_id == "RFC1:c" else [
                    tool_response("get_section", {"section_id": "RFC1:s"}), payload]
                with self.assertRaisesRegex(ValueError, "supplied source block"):
                    self.extract(responses)
                self.assertEqual(self.trace[-1]["status"], "invalid")
                self.assertIn("content", self.trace[-1])

    def test_reference_metadata_vs_resolved_content(self):
        payload = output()
        payload["semantic_units"][0]["evidence"].append({
            "path": "/requirement", "source_id": "RFC1:d", "quote": "A child definition."})
        inspect = tool_response("list_references", {"block_id": "RFC1:b"})
        with self.assertRaisesRegex(ValueError, "supplied source block"):
            self.extract([inspect, payload])
        result = self.extract([inspect, tool_response(
            "read_reference", {"reference_id": "RFC1:b:R1"}, "call-2"), payload])
        self.assertEqual(result["retrieved_context_ids"], ["RFC1:d"])
        self.assertEqual(result["semantic_units"][0]["provenance"]["used_context_ids"], ("RFC1:d",))

    def test_source_snapshot_mismatch_keeps_tool_result_for_diagnosis(self):
        backend = FakeBackend([tool_response("get_block", {"block_id": "RFC1:c"})])
        agent = StructuredRequirementAgent(backend=backend, retriever=GraphRetriever(self.graph))
        with patch.object(type(agent.adapter), "execute", return_value={"id": "RFC1:c", "text": "changed"}):
            with self.assertRaisesRegex(ValueError, "differs from source graph"):
                agent.extract(self.anchor, trace=self.trace)
        self.assertEqual(self.trace[0]["tool_results"][0]["result"]["text"], "changed")

    def test_failed_tool_can_be_corrected_but_is_not_a_source(self):
        result = self.extract([
            tool_response("get_block", {"block_id": "missing"}),
            tool_response("get_block", {"block_id": "RFC1:c"}, "call-2"), output()])
        self.assertEqual(result["tool_call_count"], 2)
        self.assertEqual(result["retrieved_context_ids"], ["RFC1:c"])
        self.assertEqual(self.trace[0]["tool_results"][0]["result"]["error"]["type"], "invalid_retrieval")

    def test_duplicate_calls_and_round_limit(self):
        call = tool_response("get_block", {"block_id": "RFC1:c"})
        for duplicate in (
            tool_response("get_section", {"section_id": "RFC1:s"}),
            tool_response("get_block", {"block_id": "RFC1:c"}, "call-2"),
        ):
            with self.subTest(duplicate=duplicate), self.assertRaises(ExtractionAgentError):
                self.extract([call, duplicate])
        with self.assertRaisesRegex(ExtractionAgentError, "max_rounds"):
            self.extract([call], max_rounds=1)

    def test_invalid_content_metadata_and_legacy_shapes_are_rejected(self):
        legacy = {"semantic_units": [{"requirement": {"kind": "atom", "text": SOURCE},
                                      "semantic_review": {"rationale": [], "ambiguities": []},
                                      "used_context_ids": []}]}
        extra = output()
        extra["semantic_units"][0]["provenance"] = {"anchor_id": "invented"}
        bad_quote = output()
        bad_quote["semantic_units"][0]["evidence"][0]["quote"] = "The client <target>MUST</target>"
        for payload in ("bad JSON", legacy, extra, bad_quote):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                self.extract([payload])
        with self.assertRaisesRegex(ExtractionAgentError, "empty final"):
            self.extract([LLMResponse(None, "fake")])

    def test_opaque_and_issue_are_preserved_not_silently_repaired(self):
        payload = output()
        row = payload["semantic_units"][0]
        row["requirement"] = {"kind": "op", "name": "norm", "args": {
            "body": {"kind": "opaque", "text": SOURCE}}}
        row["issues"] = [{"path": "/requirement/args/body", "kind": "context_missing",
                          "detail": "Synthetic unresolved example; no semantic pass is asserted."}]
        unit = self.extract([payload])["semantic_units"][0]
        self.assertEqual(unit["requirement"], row["requirement"])
        self.assertEqual(unit["issues"], row["issues"])
        self.assertNotIn("decision", unit)

    def test_applicability_and_necessary_prerequisite_are_not_rewritten(self):
        # 只证明组装保留两种不同结构；模型能否根据原文选对，仍需真实样本复核。
        payload = output()
        scope = payload["semantic_units"][0]["requirement"]
        normative = copy.deepcopy(scope["body"])
        condition = {"kind": "call", "name": "ready", "args": {
            "object": {"kind": "ref", "name": "c"}}}
        alternatives = [
            {"kind": "op", "name": "when", "args": {
                "condition": condition, "body": normative}},
            {"kind": "op", "name": "norm", "args": {
                "body": {"kind": "op", "name": "requires", "args": {
                    "body": normative["args"]["body"], "condition": condition}}}},
        ]
        for body in alternatives:
            with self.subTest(operator=body["name"]):
                scope["body"] = body
                actual = self.extract([payload])["semantic_units"][0]["requirement"]
                self.assertEqual(actual, scope)

    def test_empty_and_multiple_units_have_deterministic_ids(self):
        self.assertEqual(self.extract([{"semantic_units": []}])["semantic_units"], [])
        payload = output()
        payload["semantic_units"].append(copy.deepcopy(payload["semantic_units"][0]))
        # 此处故意重复候选，只验证编号；是否应拆分必须由语义复核判断。
        units = self.extract([payload])["semantic_units"]
        self.assertEqual([unit["semantic_unit_id"] for unit in units], ["RFC1:b:A1:U1", "RFC1:b:A1:U2"])

    def test_evidence_does_not_leak_between_extractions(self):
        payload = output()
        payload["semantic_units"][0]["evidence"].append({
            "path": "/requirement", "source_id": "RFC1:c", "quote": CONTEXT})
        backend = FakeBackend([tool_response("get_block", {"block_id": "RFC1:c"}), payload, payload])
        agent = StructuredRequirementAgent(backend=backend, retriever=GraphRetriever(self.graph))
        agent.extract(self.anchor, trace=[])
        with self.assertRaisesRegex(ValueError, "supplied source block"):
            agent.extract(self.anchor, trace=[])
        self.assertEqual(len(backend.requests[-1][0]), 2)

    def test_backend_failure_preserves_trace_and_does_not_retry(self):
        with self.assertRaises(LLMBackendError):
            self.extract([LLMBackendError("fake failure")])
        self.assertEqual(self.trace, [{"round": 1, "status": "requesting", "finish_reason": None}])
        self.assertEqual(len(self.backend.requests), 1)

    def test_invalid_settings_and_empty_prompt(self):
        backend = FakeBackend([])
        for rounds in (0, -1, True, 1.5):
            with self.subTest(rounds=rounds), self.assertRaises(ValueError):
                StructuredRequirementAgent(backend=backend, retriever=GraphRetriever(self.graph),
                                          max_rounds=rounds)
        with patch.object(Path, "read_text", return_value=" \n "):
            with self.assertRaisesRegex(ValueError, "prompt must not be empty"):
                StructuredRequirementAgent(backend=backend, retriever=GraphRetriever(self.graph))
        self.assertEqual(backend.requests, [])


if __name__ == "__main__":
    unittest.main()
