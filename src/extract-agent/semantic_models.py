"""Extraction Agent 输出的局部 RFC 语义数据结构。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, TypeAlias


@dataclass(frozen=True)
class ConditionAtom:
    """条件表达式中的最小文本单元，保留 RFC 原始语言。"""

    text: str


@dataclass
class ConditionGroup:
    """由 RFC 明确表达的逻辑关系连接的一组条件。"""

    operator: Literal["AND", "OR", "NOT"]
    operands: list[ConditionExpression]


# 条件字段可以保存一个原子命题，也可以保存嵌套的逻辑表达式。
ConditionExpression: TypeAlias = ConditionAtom | ConditionGroup


@dataclass(frozen=True)
class ActionAtom:
    """动作表达式中的最小文本单元，保留 RFC 原始语言。"""

    text: str


@dataclass
class ActionGroup:
    """由 RFC 明确表达的行为关系连接的一组动作。"""

    # ALL 只表示所有动作都受约束，不表示动作并发执行。
    operator: Literal["ALL", "SEQUENCE", "CHOICE"]
    operands: list[ActionExpression]


# 动作字段可以保存一个原子行为，也可以保存嵌套的动作表达式。
ActionExpression: TypeAlias = ActionAtom | ActionGroup


@dataclass(frozen=True)
class Provenance:
    """SemanticUnit 的确定性来源和实际采用的额外上下文。"""

    anchor_id: str
    source_block_id: str
    source_section_id: str
    normative_keyword: str
    used_context_ids: tuple[str, ...] = ()


@dataclass
class SemanticCore:
    """由 LLM 从目标 Anchor 及必要上下文中提取的局部语义。"""

    subject: str | None
    precondition: ConditionExpression | None
    trigger: ConditionExpression | None
    guard: ConditionExpression | None
    action: ActionExpression | None
    variable_update: ActionExpression | None
    result: ConditionExpression | None


@dataclass
class ReviewInfo:
    """RFC 明示的理由和仍需人工关注的形式化歧义。"""

    rationale: list[str]
    ambiguities: list[str]


@dataclass
class SemanticUnit:
    """一个 Anchor 提取出的独立规范性约束。"""

    # ID 和 provenance 由本地程序确定，LLM 只提供语义和审查字段。
    semantic_unit_id: str
    provenance: Provenance
    semantic_core: SemanticCore
    semantic_review: ReviewInfo
