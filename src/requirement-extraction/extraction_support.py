"""Shared extraction errors, retrieval checks and source provenance."""
from dataclasses import dataclass
import json
from llm_backend import LLMToolCall

class ExtractionAgentError(RuntimeError):
    """多轮提取无法安全完成时抛出的异常。"""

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

@dataclass(frozen=True)
class Provenance:
    """SemanticUnit 的确定性来源和实际采用的额外上下文。"""

    anchor_id: str
    source_block_id: str
    source_section_id: str
    normative_keyword: str
    used_context_ids: tuple[str, ...] = ()
