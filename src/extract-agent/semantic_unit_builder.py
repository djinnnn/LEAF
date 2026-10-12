"""把已验证的模型 JSON 转换为带确定性 provenance 的 SemanticUnit。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal, cast

from extraction_output import JsonObject
from semantic_models import (
    ActionAtom,
    ActionExpression,
    ActionGroup,
    ConditionAtom,
    ConditionExpression,
    ConditionGroup,
    Provenance,
    ReviewInfo,
    SemanticCore,
    SemanticUnit,
)


if TYPE_CHECKING:
    # Anchor 只用于静态类型检查，运行时由当前 DocumentGraph 提供实例。
    from data_models import BCP14Anchor


def build_semantic_units(
    payload: JsonObject,
    *,
    anchor: BCP14Anchor,
    source_section_id: str,
) -> tuple[SemanticUnit, ...]:
    """为一个 Anchor 的已验证模型结果补充 ID 和 provenance。"""

    # 每个输出 unit 都共享原始 Anchor 来源，但保留各自采用的额外上下文。
    semantic_units: list[SemanticUnit] = []
    for index, row in enumerate(payload["semantic_units"], start=1):
        provenance = Provenance(
            anchor_id=anchor.id,
            source_block_id=anchor.block_id,
            source_section_id=source_section_id,
            normative_keyword=anchor.keyword.value,
            used_context_ids=tuple(row["used_context_ids"]),
        )
        semantic_units.append(
            SemanticUnit(
                semantic_unit_id=f"{anchor.id}:U{index}",
                provenance=provenance,
                semantic_core=_build_semantic_core(row["semantic_core"]),
                semantic_review=_build_review_info(row["semantic_review"]),
            )
        )
    return tuple(semantic_units)


def _build_semantic_core(data: JsonObject) -> SemanticCore:
    """把一个已验证 semantic_core 转换为强类型数据结构。"""

    return SemanticCore(
        subject=data["subject"],
        precondition=_build_condition_expression(data["precondition"]),
        trigger=_build_condition_expression(data["trigger"]),
        guard=_build_condition_expression(data["guard"]),
        action=_build_action_expression(data["action"]),
        variable_update=_build_action_expression(data["variable_update"]),
        result=_build_condition_expression(data["result"]),
    )


def _build_review_info(data: JsonObject) -> ReviewInfo:
    """复制已验证的审查字段，避免保留模型 JSON 中的可变列表引用。"""

    return ReviewInfo(
        rationale=list(data["rationale"]),
        ambiguities=list(data["ambiguities"]),
    )


def _build_condition_expression(data: object) -> ConditionExpression | None:
    """递归构造 ConditionAtom 或 ConditionGroup。"""

    if data is None:
        return None
    expression = cast(JsonObject, data)
    if "text" in expression:
        return ConditionAtom(text=expression["text"])

    # JSON 已通过 operator 和 operands 校验，此处只完成类型恢复。
    operator = cast(Literal["AND", "OR", "NOT"], expression["operator"])
    return ConditionGroup(
        operator=operator,
        operands=[
            cast(ConditionExpression, _build_condition_expression(operand))
            for operand in expression["operands"]
        ],
    )


def _build_action_expression(data: object) -> ActionExpression | None:
    """递归构造 ActionAtom 或 ActionGroup。"""

    if data is None:
        return None
    expression = cast(JsonObject, data)
    if "text" in expression:
        return ActionAtom(text=expression["text"])

    # JSON 已保证所有 group operand 均为非空 ActionExpression。
    operator = cast(
        Literal["ALL", "SEQUENCE", "CHOICE"],
        expression["operator"],
    )
    return ActionGroup(
        operator=operator,
        operands=[
            cast(ActionExpression, _build_action_expression(operand))
            for operand in expression["operands"]
        ],
    )
