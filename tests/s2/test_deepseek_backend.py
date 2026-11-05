"""Offline DeepSeek thinking/tool-loop checks; no credentials or network used."""
import copy
import io
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
for folder in ("src", "src/rfc-preprocessor", "src/retrieval", "src/requirement-extraction", "scripts"):
    sys.path.insert(0, str(ROOT / folder))

from llm_backend import (LLMBackendError, LLMMessage, OpenAICompatibleBackend,
                         _message_to_data, _parse_response, load_llm_backend)
from retrieval_tools import GraphRetriever
from run_s2 import restore_checkpoint
from structured_requirement_pipeline import StructuredRequirementPipeline
from test_structured_requirement_agent import graph_fixture, output


class HTTPResponse(io.BytesIO):
    headers = {}

    def __init__(self, message):
        super().__init__(json.dumps({"model": "offline-deepseek", "choices": [
            {"message": message, "finish_reason": "tool_calls" if message.get("tool_calls") else "stop"}
        ]}).encode())


def tool_message(reason, call_id):
    return {"content": None, "reasoning_content": reason, "tool_calls": [{
        "id": call_id, "type": "function", "function": {
            "name": "get_block", "arguments": json.dumps({"block_id": "RFC1:c"})}}]}


class DeepSeekBackendTests(unittest.TestCase):
    def backend(self, **settings):
        return OpenAICompatibleBackend(api_key="offline-test-key", model="deepseek-v4-pro",
                                       base_url="https://api.deepseek.com", schema_mode="json_object",
                                       **settings)

    def test_config_loads_pro_thinking_without_reading_env_file(self):
        config = b'''provider = "deepseek"
[providers.deepseek]
base_url = "https://api.deepseek.com"
model = "deepseek-v4-pro"
api_key_env = "DEEPSEEK_API_KEY"
schema_mode = "json_object"
timeout = 300
thinking = "enabled"
reasoning_effort = "high"
'''
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "offline-test-key"}), \
                patch.object(Path, "open", return_value=io.BytesIO(config)):
            backend = load_llm_backend(Path("offline-config.toml"))
        self.assertEqual(backend.model, "deepseek-v4-pro")
        self.assertEqual(backend.base_url, "https://api.deepseek.com")
        self.assertEqual((backend.thinking, backend.reasoning_effort), ("enabled", "high"))
        self.assertEqual(backend.schema_mode, "json_object")
        self.assertEqual(backend.timeout, 300)

    def test_tool_and_format_retry_history_survives_in_both_s2_sessions(self):
        messages = [
            tool_message("extract-tool", "extract-call"),
            {"content": "broken JSON", "reasoning_content": "extract-invalid"},
            {"content": json.dumps(output()), "reasoning_content": "extract-final"},
            tool_message("review-tool", "review-call"),
            {"content": "broken report", "reasoning_content": "review-invalid"},
            {"content": json.dumps({"decision": "pass", "issues": []}),
             "reasoning_content": "review-final"},
        ]
        expected_history = [[], ["extract-tool"], ["extract-tool", "extract-invalid"],
                            [], ["review-tool"], ["review-tool", "review-invalid"]]
        wire_requests = []

        def respond(request, **kwargs):
            payload = json.loads(request.data)
            n = len(wire_requests)
            wire_requests.append(payload)
            self.assertEqual(payload["thinking"], {"type": "enabled"})
            self.assertEqual(payload["reasoning_effort"], "high")
            self.assertEqual(payload["response_format"], {"type": "json_object"})
            self.assertTrue(payload["tools"])
            assistant = [m for m in payload["messages"] if m["role"] == "assistant"]
            self.assertEqual([m["reasoning_content"] for m in assistant], expected_history[n])
            for message in payload["messages"]:
                if message["role"] != "assistant":
                    self.assertNotIn("reasoning_content", message)
            if assistant:
                call_id = "extract-call" if n < 3 else "review-call"
                self.assertEqual(assistant[0]["tool_calls"][0]["id"], call_id)
                self.assertTrue(any(m.get("tool_call_id") == call_id for m in payload["messages"]))
            return HTTPResponse(messages[n])

        graph = graph_fixture()
        pipeline = StructuredRequirementPipeline(
            backend=self.backend(thinking="enabled", reasoning_effort="high"),
            retriever=GraphRetriever(graph))
        record, checkpoints = {}, []
        with patch("llm_backend.urlopen", side_effect=respond):
            pipeline.run(graph.anchors["RFC1:b:A1"], record=record,
                         checkpoint=lambda: checkpoints.append(json.loads(json.dumps(record))))
        self.assertEqual(len(wire_requests), 6)
        self.assertEqual(record["status"], "accepted")
        attempt = checkpoints[-1]["attempts"][0]
        self.assertEqual([x["reasoning_content"] for x in attempt["extraction_trace"]],
                         ["extract-tool", "extract-invalid", "extract-final"])
        self.assertEqual([x["reasoning_content"] for x in attempt["review_trace"]],
                         ["review-tool", "review-invalid", "review-final"])
        self.assertEqual(attempt["extraction_trace"][0]["finish_reason"], "tool_calls")

    def test_unconfigured_and_disabled_payloads(self):
        for mode in (None, "disabled"):
            with self.subTest(mode=mode), patch("llm_backend.urlopen", return_value=HTTPResponse(
                    {"content": "{}"})) as send:
                response = self.backend(thinking=mode).generate([LLMMessage("user", "test")])
                payload = json.loads(send.call_args.args[0].data)
                if mode is None:
                    self.assertNotIn("thinking", payload)
                else:
                    self.assertEqual(payload["thinking"], {"type": "disabled"})
                self.assertNotIn("reasoning_effort", payload)
                self.assertIsNone(response.reasoning_content)
                self.assertNotIn("reasoning_content", _message_to_data(LLMMessage("assistant", "{}")))

    def test_reasoning_empty_null_and_invalid_types(self):
        for value in (None, "", "  retain exact whitespace\n"):
            response = _parse_response({"choices": [{"message": {
                "content": "{}", "reasoning_content": value}}]},
                configured_model="fake", request_id=None)
            serialized = _message_to_data(LLMMessage("assistant", response.content,
                                                     reasoning_content=response.reasoning_content))
            if value is None:
                self.assertNotIn("reasoning_content", serialized)
            else:
                self.assertEqual(serialized["reasoning_content"], value)
        with self.assertRaisesRegex(LLMBackendError, "reasoning_content"):
            _parse_response({"choices": [{"message": {"content": "{}", "reasoning_content": {}}}]},
                            configured_model="fake", request_id=None)
        with self.assertRaisesRegex(ValueError, "reasoning_content"):
            _message_to_data(LLMMessage("user", "test", reasoning_content="not assistant"))

    def test_invalid_thinking_configuration(self):
        for settings in ({"thinking": True}, {"thinking": "invalid"},
                         {"reasoning_effort": "invalid"}, {"reasoning_effort": []},
                         {"thinking": "disabled", "reasoning_effort": "high"}):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                self.backend(**settings)

    def test_resume_rejects_changed_or_unrecorded_thinking_settings(self):
        current = dict(schema_version=2, stage="S2", representation="structured_requirement_reviewed",
                       source_graph_sha256="graph", prompt_sha256="extract", review_prompt_sha256="review",
                       schema_sha256="schema", requested_model="deepseek-v4-pro", schema_mode="json_object",
                       requested_anchor_ids=["RFC1:b:A1"], repeat=1, max_rounds=12, max_repairs=2,
                       max_requests=1000, started_at="original", anchor_runs=[], request_metrics=[],
                       thinking="enabled", reasoning_effort="high")
        restore_checkpoint(copy.deepcopy(current), copy.deepcopy(current))
        for key in ("thinking", "reasoning_effort"):
            for value in (None, "changed"):
                previous = copy.deepcopy(current)
                if value is None:
                    previous.pop(key)
                else:
                    previous[key] = value
                with self.subTest(key=key, value=value), self.assertRaisesRegex(ValueError, "resume mismatch"):
                    restore_checkpoint(previous, copy.deepcopy(current))


if __name__ == "__main__":
    unittest.main()
