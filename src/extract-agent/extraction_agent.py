"""围绕单个 BCP14Anchor 执行按需检索的多轮语义提取。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from extraction_output import (
    ExtractionOutputError,
    SEMANTIC_EXTRACTION_SCHEMA,
    parse_extraction_output,
)
from llm_backend import LLMBackend, LLMMessage, LLMToolCall
from retrieval_tool_adapter import RetrievalToolAdapter
from retrieval_tools import GraphRetriever
from semantic_models import SemanticUnit
from semantic_unit_builder import build_semantic_units


if TYPE_CHECKING:
    # 仅用于静态类型检查，避免源码目录连字符影响运行时 package 导入。
    from data_models import BCP14Anchor


DEFAULT_PROMPT_PATH = (
    Path(__file__).resolve().parent / "prompts" / "semantic_extraction.txt"
)


@dataclass(frozen=True)
class ExtractionResult:
    """单个 Anchor 完成提取后的原始结果和最小运行统计。"""

    content: str
    model: str
    rounds: int
    tool_call_count: int
    semantic_units: tuple[SemanticUnit, ...]


class ExtractionAgentError(RuntimeError):
    """多轮提取无法安全完成时抛出的异常。"""


class ExtractionAgent:
    """为一个 Anchor 维护独立的原生 tool-calling 对话。"""

    def __init__(
        self,
        *,
        backend: LLMBackend,
        retriever: GraphRetriever,
        prompt_path: Path = DEFAULT_PROMPT_PATH,
        max_rounds: int = 8,
    ) -> None:
        """绑定 backend、确定性检索器、系统 prompt 和轮数上限。"""

        # 多轮上限必须为正，确保任何 provider 行为下都能确定性终止。
        if max_rounds < 1:
            raise ValueError("max_rounds must be at least 1")

        # Prompt 在 Agent 创建时读取一次，同一批任务使用相同的规则快照。
        system_prompt = prompt_path.read_text(encoding="utf-8").strip()
        if not system_prompt:
            raise ValueError(f"extraction prompt is empty: {prompt_path}")

        self._backend = backend
        self._retriever = retriever
        self._tool_adapter = RetrievalToolAdapter(retriever)
        self._system_prompt = system_prompt
        self._max_rounds = max_rounds

    def extract(self, anchor: BCP14Anchor) -> ExtractionResult:
        """围绕一个 Anchor 循环检索，直到模型返回最终 JSON 文本。"""

        # 初始 Block 是 prompt 规定的最低解释上下文，不算一次工具检索。
        target_block = self._retriever.get_block(anchor.block_id)
        target = {
            "target": {
                "anchor": {
                    "id": anchor.id,
                    "block_id": anchor.block_id,
                    "keyword": anchor.keyword.value,
                    "start_offset": anchor.start_offset,
                    "end_offset": anchor.end_offset,
                },
                "block": target_block,
            }
        }

        # 每个 Anchor 都从全新的两条消息开始，防止其他任务的上下文污染。
        messages = [
            LLMMessage(role="system", content=self._system_prompt),
            LLMMessage(
                role="user",
                content=json.dumps(target, ensure_ascii=False),
            ),
        ]
        seen_call_ids: set[str] = set()
        seen_retrievals: set[tuple[str, str]] = set()
        tool_call_count = 0

        # 一轮表示一次模型响应；工具结果加入历史后才开始下一轮模型响应。
        for round_number in range(1, self._max_rounds + 1):
            response = self._backend.generate(
                messages,
                tools=self._tool_adapter.tools,
                response_schema=SEMANTIC_EXTRACTION_SCHEMA,
            )
            messages.append(
                LLMMessage(
                    role="assistant",
                    content=response.content,
                    tool_calls=response.tool_calls,
                )
            )

            # 没有工具调用表示模型已结束检索并提交当前 Anchor 的最终结果。
            if not response.tool_calls:
                if response.content is None or not response.content.strip():
                    raise ExtractionAgentError(
                        "LLM returned an empty final extraction result"
                    )

                # Provider 约束只是提示；最终内容仍由本地代码独立严格校验。
                try:
                    parsed_output = parse_extraction_output(response.content)
                except ExtractionOutputError as error:
                    raise ExtractionAgentError(
                        f"invalid final extraction output: {error}"
                    ) from error

                # ID 与 provenance 由当前 Anchor 和来源 Block 确定性补充。
                semantic_units = build_semantic_units(
                    parsed_output,
                    anchor=anchor,
                    source_section_id=target_block["section_id"],
                )
                return ExtractionResult(
                    content=response.content,
                    model=response.model,
                    rounds=round_number,
                    tool_call_count=tool_call_count,
                    semantic_units=semantic_units,
                )

            # 同一响应中的每个 tool call 都必须获得一条对应的 tool message。
            for tool_call in response.tool_calls:
                _check_tool_call(
                    tool_call,
                    seen_call_ids=seen_call_ids,
                    seen_retrievals=seen_retrievals,
                )
                tool_call_count += 1

                # 可恢复的名称、参数或图查询错误作为工具结果交给模型修正。
                try:
                    tool_result = self._tool_adapter.execute(tool_call)
                except ValueError as error:
                    tool_result = {
                        "error": {
                            "type": "invalid_retrieval",
                            "message": str(error),
                        }
                    }

                messages.append(
                    LLMMessage(
                        role="tool",
                        tool_call_id=tool_call.id,
                        content=json.dumps(tool_result, ensure_ascii=False),
                    )
                )

        # 最后一轮若仍请求工具，结果虽已执行，但不能再无限追加模型轮次。
        raise ExtractionAgentError(
            f"extraction exceeded max_rounds={self._max_rounds} "
            f"for anchor {anchor.id}"
        )


def _check_tool_call(
    tool_call: LLMToolCall,
    *,
    seen_call_ids: set[str],
    seen_retrievals: set[tuple[str, str]],
) -> None:
    """拒绝重复调用 ID 和完全相同的重复检索。"""

    # tool_call_id 是 assistant 调用与 tool 结果之间的关联键，必须唯一。
    if tool_call.id in seen_call_ids:
        raise ExtractionAgentError(
            f"duplicate tool call ID: {tool_call.id}"
        )

    # 参数规范化后构成检索签名，阻止同一任务重复读取同一份上下文。
    arguments_key = json.dumps(
        dict(tool_call.arguments),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    retrieval_key = (tool_call.name, arguments_key)
    if retrieval_key in seen_retrievals:
        raise ExtractionAgentError(
            f"repeated retrieval: {tool_call.name}({arguments_key})"
        )

    seen_call_ids.add(tool_call.id)
    seen_retrievals.add(retrieval_key)
