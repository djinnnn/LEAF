"""Extraction Agent 最终 JSON 的 schema 与本地严格校验。"""

from __future__ import annotations

import json
from typing import Any


JsonObject = dict[str, Any]


# Schema 发送给支持 structured output 的 backend；本地校验不依赖 provider。
SEMANTIC_EXTRACTION_SCHEMA: JsonObject = {
    "type": "object",
    "properties": {
        "semantic_units": {
            "type": "array",
            "items": {"$ref": "#/$defs/semantic_unit"},
        }
    },
    "required": ["semantic_units"],
    "additionalProperties": False,
    "$defs": {
        "condition_atom": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "minLength": 1},
            },
            "required": ["text"],
            "additionalProperties": False,
        },
        "condition_group": {
            "type": "object",
            "properties": {
                "operator": {"enum": ["AND", "OR", "NOT"]},
                "operands": {
                    "type": "array",
                    "items": {"$ref": "#/$defs/condition_expression"},
                    "minItems": 1,
                },
            },
            "required": ["operator", "operands"],
            "additionalProperties": False,
        },
        "condition_expression": {
            "anyOf": [
                {"$ref": "#/$defs/condition_atom"},
                {"$ref": "#/$defs/condition_group"},
            ]
        },
        "action_atom": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "minLength": 1},
            },
            "required": ["text"],
            "additionalProperties": False,
        },
        "action_group": {
            "type": "object",
            "properties": {
                "operator": {"enum": ["ALL", "SEQUENCE", "CHOICE"]},
                "operands": {
                    "type": "array",
                    "items": {"$ref": "#/$defs/action_expression"},
                    "minItems": 2,
                },
            },
            "required": ["operator", "operands"],
            "additionalProperties": False,
        },
        "action_expression": {
            "anyOf": [
                {"$ref": "#/$defs/action_atom"},
                {"$ref": "#/$defs/action_group"},
            ]
        },
        "semantic_core": {
            "type": "object",
            "properties": {
                "subject": {"type": ["string", "null"]},
                "precondition": {
                    "anyOf": [
                        {"$ref": "#/$defs/condition_expression"},
                        {"type": "null"},
                    ]
                },
                "trigger": {
                    "anyOf": [
                        {"$ref": "#/$defs/condition_expression"},
                        {"type": "null"},
                    ]
                },
                "guard": {
                    "anyOf": [
                        {"$ref": "#/$defs/condition_expression"},
                        {"type": "null"},
                    ]
                },
                "action": {
                    "anyOf": [
                        {"$ref": "#/$defs/action_expression"},
                        {"type": "null"},
                    ]
                },
                "variable_update": {
                    "anyOf": [
                        {"$ref": "#/$defs/action_expression"},
                        {"type": "null"},
                    ]
                },
                "result": {
                    "anyOf": [
                        {"$ref": "#/$defs/condition_expression"},
                        {"type": "null"},
                    ]
                },
            },
            "required": [
                "subject",
                "precondition",
                "trigger",
                "guard",
                "action",
                "variable_update",
                "result",
            ],
            "additionalProperties": False,
        },
        "semantic_review": {
            "type": "object",
            "properties": {
                "rationale": {
                    "type": "array",
                    "items": {"type": "string", "minLength": 1},
                },
                "ambiguities": {
                    "type": "array",
                    "items": {"type": "string", "minLength": 1},
                },
            },
            "required": ["rationale", "ambiguities"],
            "additionalProperties": False,
        },
        "semantic_unit": {
            "type": "object",
            "properties": {
                "semantic_core": {"$ref": "#/$defs/semantic_core"},
                "semantic_review": {"$ref": "#/$defs/semantic_review"},
                "used_context_ids": {
                    "type": "array",
                    "items": {"type": "string", "minLength": 1},
                    "uniqueItems": True,
                },
            },
            "required": [
                "semantic_core",
                "semantic_review",
                "used_context_ids",
            ],
            "additionalProperties": False,
        },
    },
}


class ExtractionOutputError(ValueError):
    """最终模型内容不是约定的 extraction JSON 时抛出的异常。"""


def parse_extraction_output(content: str) -> JsonObject:
    """解析并严格校验模型最终 JSON，返回已验证的普通字典。"""

    # JSON 解码失败时保留标准库给出的行列位置，便于定位 provider 输出。
    try:
        payload = json.loads(content)
    except json.JSONDecodeError as error:
        raise ExtractionOutputError(f"invalid JSON: {error}") from error

    # 根对象只允许 semantic_units，防止模型混入 provenance 或解释字段。
    root = _require_object(payload, "$")
    _require_exact_fields(root, {"semantic_units"}, "$")
    semantic_units = _require_list(root["semantic_units"], "$.semantic_units")
    for index, semantic_unit in enumerate(semantic_units):
        _validate_semantic_unit(
            semantic_unit,
            f"$.semantic_units[{index}]",
        )
    return root


def _validate_semantic_unit(value: object, path: str) -> None:
    """校验一个不含程序侧 ID 和 provenance 的模型 SemanticUnit。"""

    unit = _require_object(value, path)
    _require_exact_fields(
        unit,
        {"semantic_core", "semantic_review", "used_context_ids"},
        path,
    )
    _validate_semantic_core(unit["semantic_core"], f"{path}.semantic_core")
    _validate_semantic_review(
        unit["semantic_review"],
        f"{path}.semantic_review",
    )
    _validate_string_list(
        unit["used_context_ids"],
        f"{path}.used_context_ids",
        require_unique=True,
    )


def _validate_semantic_core(value: object, path: str) -> None:
    """校验 SemanticCore 的字段集合及每种表达式类别。"""

    core = _require_object(value, path)
    expected_fields = {
        "subject",
        "precondition",
        "trigger",
        "guard",
        "action",
        "variable_update",
        "result",
    }
    _require_exact_fields(core, expected_fields, path)

    # subject 只接受 null 或非空字符串，不能使用对象代替实体名称。
    subject = core["subject"]
    if subject is not None:
        _require_nonempty_string(subject, f"{path}.subject")

    # 四个条件字段共享递归 ConditionExpression 结构。
    for field_name in ("precondition", "trigger", "guard", "result"):
        field_value = core[field_name]
        if field_value is not None:
            _validate_condition_expression(
                field_value,
                f"{path}.{field_name}",
            )

    # action 和 variable_update 共享递归 ActionExpression 结构。
    for field_name in ("action", "variable_update"):
        field_value = core[field_name]
        if field_value is not None:
            _validate_action_expression(
                field_value,
                f"{path}.{field_name}",
            )


def _validate_semantic_review(value: object, path: str) -> None:
    """校验 rationale 和 ambiguities 两个非空字符串列表。"""

    review = _require_object(value, path)
    _require_exact_fields(review, {"rationale", "ambiguities"}, path)
    _validate_string_list(review["rationale"], f"{path}.rationale")
    _validate_string_list(review["ambiguities"], f"{path}.ambiguities")


def _validate_condition_expression(value: object, path: str) -> None:
    """递归校验 ConditionAtom 或 ConditionGroup。"""

    expression = _require_object(value, path)
    if set(expression) == {"text"}:
        _require_nonempty_string(expression["text"], f"{path}.text")
        return
    _require_exact_fields(expression, {"operator", "operands"}, path)

    # NOT 恰好一个 operand；AND 和 OR 至少需要两个独立命题。
    operator = expression["operator"]
    if operator not in ("AND", "OR", "NOT"):
        raise ExtractionOutputError(
            f"{path}.operator must be AND, OR, or NOT"
        )
    operands = _require_list(expression["operands"], f"{path}.operands")
    expected_size = 1 if operator == "NOT" else 2
    if len(operands) < expected_size or (operator == "NOT" and len(operands) != 1):
        requirement = "exactly 1" if operator == "NOT" else "at least 2"
        raise ExtractionOutputError(
            f"{path}.operands must contain {requirement} item(s) for {operator}"
        )
    for index, operand in enumerate(operands):
        _validate_condition_expression(operand, f"{path}.operands[{index}]")


def _validate_action_expression(value: object, path: str) -> None:
    """递归校验 ActionAtom 或 ActionGroup。"""

    expression = _require_object(value, path)
    if set(expression) == {"text"}:
        _require_nonempty_string(expression["text"], f"{path}.text")
        return
    _require_exact_fields(expression, {"operator", "operands"}, path)

    # 每种 ActionGroup 都必须包含至少两个独立行为。
    operator = expression["operator"]
    if operator not in ("ALL", "SEQUENCE", "CHOICE"):
        raise ExtractionOutputError(
            f"{path}.operator must be ALL, SEQUENCE, or CHOICE"
        )
    operands = _require_list(expression["operands"], f"{path}.operands")
    if len(operands) < 2:
        raise ExtractionOutputError(
            f"{path}.operands must contain at least 2 items for {operator}"
        )
    for index, operand in enumerate(operands):
        _validate_action_expression(operand, f"{path}.operands[{index}]")


def _validate_string_list(
    value: object,
    path: str,
    *,
    require_unique: bool = False,
) -> None:
    """校验一个允许为空的非空字符串列表。"""

    items = _require_list(value, path)
    for index, item in enumerate(items):
        _require_nonempty_string(item, f"{path}[{index}]")
    if require_unique and len(items) != len(set(items)):
        raise ExtractionOutputError(f"{path} must not contain duplicate IDs")


def _require_object(value: object, path: str) -> JsonObject:
    """要求值为 JSON object，并返回便于后续访问的字典。"""

    if not isinstance(value, dict):
        raise ExtractionOutputError(f"{path} must be an object")
    return value


def _require_list(value: object, path: str) -> list[object]:
    """要求值为 JSON array，并返回列表。"""

    if not isinstance(value, list):
        raise ExtractionOutputError(f"{path} must be an array")
    return value


def _require_nonempty_string(value: object, path: str) -> str:
    """要求值为至少包含一个非空白字符的字符串。"""

    if not isinstance(value, str) or not value.strip():
        raise ExtractionOutputError(f"{path} must be a non-empty string")
    return value


def _require_exact_fields(
    value: JsonObject,
    expected_fields: set[str],
    path: str,
) -> None:
    """要求对象字段与 schema 完全一致，不接受缺失或额外字段。"""

    actual_fields = set(value)
    missing_fields = expected_fields - actual_fields
    extra_fields = actual_fields - expected_fields
    if missing_fields:
        missing = ", ".join(sorted(missing_fields))
        raise ExtractionOutputError(f"{path} is missing field(s): {missing}")
    if extra_fields:
        extra = ", ".join(sorted(extra_fields))
        raise ExtractionOutputError(f"{path} has unexpected field(s): {extra}")
