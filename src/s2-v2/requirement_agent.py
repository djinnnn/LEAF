"""独立的 S2-v2 提取器：保持原 S2 的目标、检索工具和调用控制不变。"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from pathlib import Path

from extraction_agent import (
    ExtractionAgentError,
    _check_tool_call,
    _collect_returned_entity_ids,
    _validate_used_context_ids,
)
from llm_backend import LLMBackend, LLMMessage
from requirement_output import REQUIREMENT_SCHEMA, parse_requirement_output
from retrieval_tool_adapter import RetrievalToolAdapter
from retrieval_tools import GraphRetriever
from semantic_models import Provenance


DEFAULT_PROMPT_PATH = Path(__file__).with_name("prompts") / "requirement_extraction.txt"


class RequirementAgent:
    """使用目标标记、要求树 prompt 和组装，不改写旧 Agent 或全局变量。

    为保证实验使用同样的防重复检索及上下文 ID 规则，显式复用旧模块的三个
    内部校验函数。当前不为实验重构旧代码；相应兼容行为由回归测试保护。
    """

    def __init__(self, *, backend: LLMBackend, retriever: GraphRetriever,
                 max_rounds: int = 8, prompt_path: Path = DEFAULT_PROMPT_PATH):
        if max_rounds < 1:
            raise ValueError("max_rounds must be at least 1")
        self.prompt = prompt_path.read_text(encoding="utf-8").strip()
        if not self.prompt:
            raise ValueError("extraction prompt must not be empty")
        self.prompt_sha256 = hashlib.sha256(self.prompt.encode()).hexdigest()
        self.backend = backend
        self.retriever = retriever
        self.adapter = RetrievalToolAdapter(retriever)
        self.max_rounds = max_rounds

    def extract(self, anchor, *, trace: list[dict]) -> dict:
        """trace 由调用方持有，格式失败、检索失败或中断时仍可保存已收响应。"""
        block = self.retriever.get_block(anchor.block_id)
        text = block["text"]
        start, end = anchor.start_offset, anchor.end_offset
        # 偏移属于原始 block；先验证再插入阅读标记。多词规范词在枚举中
        # 使用下划线，在 RFC 正文中使用空格，不能直接拿枚举值比较正文。
        if (type(start) is not int or type(end) is not int
                or not 0 <= start < end <= len(text)
                or text[start:end] != anchor.keyword.value.replace("_", " ")):
            raise ValueError(f"invalid target keyword span for {anchor.id}")
        # 只在额外文本副本中标记本次目标，不改写 block.text 或来源偏移。
        # 按位置切片可区分同段内重复出现的规范词，不能用全局字符串替换。
        marked_text = text[:start] + "<target>" + text[start:end] + "</target>" + text[end:]
        target = {"target": {
            "anchor": {"id": anchor.id, "block_id": anchor.block_id,
                       "keyword": anchor.keyword.value,
                       "start_offset": anchor.start_offset, "end_offset": anchor.end_offset},
            "block": block,
            "marked_text": marked_text,
        }}
        messages = [LLMMessage("system", self.prompt),
                    LLMMessage("user", json.dumps(target, ensure_ascii=False))]
        seen_ids, seen_retrievals, retrieved = set(), set(), set()
        tool_count = 0
        for round_number in range(1, self.max_rounds + 1):
            entry = {"round": round_number, "status": "requesting"}
            trace.append(entry)
            response = self.backend.generate(messages, tools=self.adapter.tools,
                                             response_schema=REQUIREMENT_SCHEMA)
            entry.update(status="received", model=response.model, content=response.content,
                         tool_calls=[asdict(call) for call in response.tool_calls], tool_results=[])
            messages.append(LLMMessage("assistant", response.content, tool_calls=response.tool_calls))
            if not response.tool_calls:
                if not isinstance(response.content, str) or not response.content.strip():
                    raise ExtractionAgentError("empty final extraction output")
                payload = parse_requirement_output(response.content)
                _validate_used_context_ids(payload, retrieved_context_ids=retrieved)
                units = []
                for index, row in enumerate(payload["semantic_units"], 1):
                    provenance = Provenance(
                        anchor.id, anchor.block_id, block["section_id"],
                        anchor.keyword.value, tuple(row["used_context_ids"]))
                    units.append({
                        "semantic_unit_id": f"{anchor.id}:U{index}",
                        "provenance": asdict(provenance),
                        "requirement": row["requirement"],
                        "semantic_review": row["semantic_review"],
                    })
                entry["status"] = "validated"
                return {"model": response.model, "rounds": round_number,
                        "tool_call_count": tool_count,
                        "retrieved_context_ids": sorted(retrieved), "semantic_units": units}

            for call in response.tool_calls:
                _check_tool_call(call, seen_call_ids=seen_ids, seen_retrievals=seen_retrievals)
                tool_count += 1
                try:
                    result = self.adapter.execute(call)
                except ValueError as error:
                    result = {"error": {"type": "invalid_retrieval", "message": str(error)}}
                else:
                    retrieved.update(_collect_returned_entity_ids(result))
                    retrieved.discard(anchor.block_id)
                entry["tool_results"].append({"tool_call_id": call.id, "result": result})
                messages.append(LLMMessage("tool", json.dumps(result, ensure_ascii=False), tool_call_id=call.id))
        raise ExtractionAgentError(f"extraction exceeded max_rounds={self.max_rounds} for {anchor.id}")
