"""把确定性 GraphRetriever 暴露为 LLM 原生 function tools。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from llm_backend import LLMTool, LLMToolCall
from retrieval_tools import GraphRetriever, JsonObject


# 六个工具的 schema 与 extraction prompt 中公开的工具接口保持一致。
RETRIEVAL_TOOLS: tuple[LLMTool, ...] = (
    LLMTool(
        name="get_block",
        description="Read one specific Block by its exact block ID.",
        parameters={
            "type": "object",
            "properties": {
                "block_id": {
                    "type": "string",
                    "description": "Exact ID of the Block to read.",
                }
            },
            "required": ["block_id"],
            "additionalProperties": False,
        },
    ),
    LLMTool(
        name="get_neighbors",
        description="Read nearby Blocks in the same Section as one Block.",
        parameters={
            "type": "object",
            "properties": {
                "block_id": {
                    "type": "string",
                    "description": "Exact ID of the target Block.",
                },
                "before": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Number of preceding Blocks to read.",
                },
                "after": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Number of following Blocks to read.",
                },
            },
            "required": ["block_id", "before", "after"],
            "additionalProperties": False,
        },
    ),
    LLMTool(
        name="get_section",
        description=(
            "Read one Section, its directly contained Blocks, and direct child "
            "Section metadata."
        ),
        parameters={
            "type": "object",
            "properties": {
                "section_id": {
                    "type": "string",
                    "description": "Exact ID of the Section to read.",
                }
            },
            "required": ["section_id"],
            "additionalProperties": False,
        },
    ),
    LLMTool(
        name="get_structural_group",
        description=(
            "Read Blocks in the same registered list, definition container, "
            "or other structural group as one Block, together with Blocks "
            "structurally nested under the requested Block."
        ),
        parameters={
            "type": "object",
            "properties": {
                "block_id": {
                    "type": "string",
                    "description": "Exact ID of a Block in the group.",
                }
            },
            "required": ["block_id"],
            "additionalProperties": False,
        },
    ),
    LLMTool(
        name="list_references",
        description=(
            "List explicit registered references originating from one Block "
            "without reading target content."
        ),
        parameters={
            "type": "object",
            "properties": {
                "block_id": {
                    "type": "string",
                    "description": "Exact ID of the source Block.",
                }
            },
            "required": ["block_id"],
            "additionalProperties": False,
        },
    ),
    LLMTool(
        name="read_reference",
        description=(
            "Read the deterministically resolved target of one registered "
            "reference, or its Document navigation metadata."
        ),
        parameters={
            "type": "object",
            "properties": {
                "reference_id": {
                    "type": "string",
                    "description": "Exact ID returned by list_references.",
                }
            },
            "required": ["reference_id"],
            "additionalProperties": False,
        },
    ),
)


# 本地参数规范用于校验 provider 返回的数据，不能只依赖模型遵守 JSON Schema。
_ARGUMENT_SPECS: Mapping[str, Mapping[str, type[object]]] = {
    "get_block": {"block_id": str},
    "get_neighbors": {"block_id": str, "before": int, "after": int},
    "get_section": {"section_id": str},
    "get_structural_group": {"block_id": str},
    "list_references": {"block_id": str},
    "read_reference": {"reference_id": str},
}


@dataclass(frozen=True)
class RetrievalToolAdapter:
    """校验 LLM 工具调用并派发到一份确定性的 GraphRetriever。"""

    retriever: GraphRetriever

    @property
    def tools(self) -> tuple[LLMTool, ...]:
        """返回可直接传给 LLM backend 的只读工具定义。"""

        return RETRIEVAL_TOOLS

    def execute(self, tool_call: LLMToolCall) -> JsonObject:
        """执行一项白名单内的工具调用并返回 JSON 可序列化结果。"""

        # 在派发前重新校验模型参数，使 provider 侧 schema 约束不是唯一防线。
        arguments = _validate_arguments(tool_call.name, tool_call.arguments)

        # 显式分支保证模型只能访问这六个只读方法，不能构造任意属性调用。
        if tool_call.name == "get_block":
            return self.retriever.get_block(arguments["block_id"])
        if tool_call.name == "get_neighbors":
            return self.retriever.get_neighbors(
                arguments["block_id"],
                before=arguments["before"],
                after=arguments["after"],
            )
        if tool_call.name == "get_section":
            return self.retriever.get_section(arguments["section_id"])
        if tool_call.name == "get_structural_group":
            return self.retriever.get_structural_group(arguments["block_id"])
        if tool_call.name == "list_references":
            return self.retriever.list_references(arguments["block_id"])
        if tool_call.name == "read_reference":
            return self.retriever.read_reference(arguments["reference_id"])

        # _validate_arguments 已拒绝未知名称；此分支仅保护未来修改不一致。
        raise ValueError(f"unsupported retrieval tool: {tool_call.name}")


def _validate_arguments(
    tool_name: str,
    arguments: Mapping[str, object],
) -> dict[str, Any]:
    """校验一项工具调用的参数集合、类型和基础值域。"""

    # 未知工具名在接触 GraphRetriever 前失败，形成明确的 dispatch 白名单。
    specification = _ARGUMENT_SPECS.get(tool_name)
    if specification is None:
        raise ValueError(f"unsupported retrieval tool: {tool_name}")

    # 必需字段和额外字段同时检查，与公开的 additionalProperties=false 一致。
    expected_names = set(specification)
    actual_names = set(arguments)
    missing_names = expected_names - actual_names
    extra_names = actual_names - expected_names
    if missing_names:
        missing = ", ".join(sorted(missing_names))
        raise ValueError(f"missing arguments for {tool_name}: {missing}")
    if extra_names:
        extra = ", ".join(sorted(extra_names))
        raise ValueError(f"unexpected arguments for {tool_name}: {extra}")

    # bool 是 int 的子类，因此整数参数需要单独拒绝布尔值。
    validated: dict[str, Any] = {}
    for name, expected_type in specification.items():
        value = arguments[name]
        if expected_type is int:
            if not isinstance(value, int) or isinstance(value, bool):
                raise ValueError(f"{tool_name}.{name} must be an integer")
        elif not isinstance(value, expected_type):
            raise ValueError(
                f"{tool_name}.{name} must be a {expected_type.__name__}"
            )
        if expected_type is str and not value:
            raise ValueError(f"{tool_name}.{name} must not be empty")
        validated[name] = value

    # 邻接窗口只允许非负值，与 GraphRetriever 的确定性切片规则保持一致。
    for name in ("before", "after"):
        if name in validated and validated[name] < 0:
            raise ValueError(f"{tool_name}.{name} must be non-negative")

    return validated
