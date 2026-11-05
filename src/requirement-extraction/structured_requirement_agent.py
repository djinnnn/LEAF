"""结构化要求提取：模型生成局部语义，程序校验结构、证据和来源。

格式反馈由模型重答，程序不改写语义；独立复核和有界修正由 pipeline 负责。
"""

from __future__ import annotations

from dataclasses import asdict
import hashlib
import json
from pathlib import Path

from extraction_support import ExtractionAgentError, _check_tool_call
from llm_backend import LLMBackend, LLMMessage
from retrieval_tool_adapter import RetrievalToolAdapter
from retrieval_tools import GraphRetriever
from extraction_support import Provenance
from structured_requirement import (
    STRUCTURED_OUTPUT_SCHEMA,
    parse_structured_output,
    used_context_ids,
)


DEFAULT_PROMPT_PATH = Path(__file__).with_name("prompts") / "structured_requirement_extraction.txt"


class StructuredRequirementAgent:
    """每个 anchor 使用独立会话；实例不保存跨 anchor 的证据或模型消息。"""

    def __init__(self, *, backend: LLMBackend, retriever: GraphRetriever,
                 max_rounds: int = 8, prompt_path: Path = DEFAULT_PROMPT_PATH,
                 max_validation_retries: int = 0):
        if type(max_rounds) is not int or max_rounds < 1:
            raise ValueError("max_rounds must be a positive integer")
        if type(max_validation_retries) is not int or max_validation_retries < 0:
            raise ValueError("max_validation_retries must be a nonnegative integer")
        self.prompt = prompt_path.read_text(encoding="utf-8").strip()
        if not self.prompt:
            raise ValueError("extraction prompt must not be empty")
        self.prompt_sha256 = hashlib.sha256(self.prompt.encode()).hexdigest()
        self.backend = backend
        self.retriever = retriever
        self.adapter = RetrievalToolAdapter(retriever)
        self.max_rounds = max_rounds
        self.max_validation_retries = max_validation_retries

    def _collect_sources(self, value, sources: dict[str, str]) -> None:
        """只收集工具实际返回的 block 正文，不把整张图或导航信息当作证据。

        递归兼容邻居、结构组、章节及引用结果。图查询只核对已经返回的正文，
        不补读结果中只有 ID 的节点，也不将 document 全文冒充 block。
        """
        if isinstance(value, dict):
            if isinstance(value.get("id"), str) and isinstance(value.get("text"), str):
                try:
                    block = self.retriever.get_block(value["id"])
                except ValueError:
                    pass
                else:
                    if block["text"] != value["text"]:
                        raise ValueError("retrieved block differs from source graph")
                    sources[block["id"]] = block["text"]
            for child in value.values():
                self._collect_sources(child, sources)
        elif isinstance(value, list):
            for child in value:
                self._collect_sources(child, sources)

    def extract(self, anchor, *, trace: list[dict], feedback=None, context_trace=()) -> dict:
        """返回局部 SU；trace 由调用方持有，失败时仍保留已收到的原始响应。

        validated 仅表示结构、绑定和引证校验通过，不表示语义正确或可直接
        交给 S3。retrieved_context_ids 仅统计本会话新读取的额外 block，
        reused_context_ids 记录修正时已经提供的正文；
        provenance.used_context_ids 则从各 SU 的 evidence 确定性推导。
        """
        block = self.retriever.get_block(anchor.block_id)
        text = block["text"]
        start, end = anchor.start_offset, anchor.end_offset
        if (type(start) is not int or type(end) is not int
                or not 0 <= start < end <= len(text)
                or text[start:end] != anchor.keyword.value.replace("_", " ")):
            raise ValueError(f"invalid target keyword span for {anchor.id}")
        # 标记只存在于阅读副本；引用必须来自未修改的 block.text。
        target = {"target": {
            "anchor": {"id": anchor.id, "block_id": anchor.block_id,
                       "keyword": anchor.keyword.value, "start_offset": start, "end_offset": end},
            "block": block,
            "marked_text": text[:start] + "<target>" + text[start:end] + "</target>" + text[end:],
        }}
        sources = {block["id"]: text}
        # 修正使用新会话，只复用已核对图快照的工具正文，不继承上一轮推理。
        for entry in context_trace:
            for returned in entry.get("tool_results", []):
                self._collect_sources(returned["result"], sources)
        initial_ids = set(sources)
        if feedback is not None:
            target["repair_request"] = feedback
        if len(sources) > 1:
            target["context_blocks"] = [{"id": key, "text": value} for key, value in sources.items()
                                         if key != block["id"]]
        messages = [LLMMessage("system", self.prompt),
                    LLMMessage("user", json.dumps(target, ensure_ascii=False))]
        seen_ids, seen_retrievals = set(), set()
        tool_count = 0
        validation_retries = 0
        for number in range(1, self.max_rounds + 1):
            entry = {"round": number, "status": "requesting", "finish_reason": None}
            trace.append(entry)
            response = self.backend.generate(messages, tools=self.adapter.tools,
                                             response_schema=STRUCTURED_OUTPUT_SCHEMA)
            entry.update(status="received", model=response.model, content=response.content,
                         finish_reason=response.metadata.get("finish_reason"),
                         tool_calls=[asdict(call) for call in response.tool_calls], tool_results=[])
            if response.reasoning_content is not None:
                entry["reasoning_content"] = response.reasoning_content
            messages.append(LLMMessage("assistant", response.content, tool_calls=response.tool_calls,
                                       reasoning_content=response.reasoning_content))
            if not response.tool_calls:
                if not isinstance(response.content, str) or not response.content.strip():
                    raise ExtractionAgentError("empty final extraction output")
                try:
                    payload = parse_structured_output(response.content, sources=sources)
                except ValueError as error:
                    # 原样保存失败响应；不搬移字段、不补树。反馈也是模型输入，
                    # 不是语义修正或通过复核。次数和总轮数双重限制请求预算。
                    entry.update(status="invalid", validation_error=str(error))
                    if validation_retries >= self.max_validation_retries:
                        raise
                    validation_retries += 1
                    messages.append(LLMMessage("user", json.dumps({
                        "validation_error": str(error),
                        "instruction": "Return the complete corrected JSON, not a patch. "
                        "Each semantic_units item has exactly requirement, evidence, issues as siblings. "
                        "Fix the reported structural/evidence error without dropping source meaning. "
                        "This feedback is not semantic approval.",
                    }, ensure_ascii=False)))
                    continue
                units = []
                for index, row in enumerate(payload["semantic_units"], 1):
                    provenance = Provenance(
                        anchor.id, anchor.block_id, block["section_id"], anchor.keyword.value,
                        tuple(used_context_ids(row, source_block_id=block["id"])))
                    # 不改变树、分配规范强度或填补语义；只添加程序拥有的来源字段。
                    units.append({"semantic_unit_id": f"{anchor.id}:U{index}",
                                  "provenance": asdict(provenance), **row})
                entry["status"] = "validated"
                return {"model": response.model, "rounds": number, "tool_call_count": tool_count,
                        "retrieved_context_ids": sorted(set(sources) - initial_ids),
                        "reused_context_ids": sorted(initial_ids - {block["id"]}),
                        "semantic_units": units}

            for call in response.tool_calls:
                _check_tool_call(call, seen_call_ids=seen_ids, seen_retrievals=seen_retrievals)
                tool_count += 1
                try:
                    result = self.adapter.execute(call)
                except ValueError:
                    # 参数错误可在后续轮次纠正；不把错误消息作为可引用的规范正文。
                    result = {"error": {"type": "invalid_retrieval",
                                        "message": "Check tool name and arguments."}}
                entry["tool_results"].append({"tool_call_id": call.id, "result": result})
                self._collect_sources(result, sources)
                messages.append(LLMMessage("tool", json.dumps(result, ensure_ascii=False),
                                           tool_call_id=call.id))
        raise ExtractionAgentError(f"extraction exceeded max_rounds={self.max_rounds} for {anchor.id}")
