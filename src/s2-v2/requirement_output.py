"""S2-v2 的最小要求树：只校验表示，不判断规范语义是否正确。

实验版直接保存 JSON 树，避免在尚待比较的结构外再维护一套数据类。
来源、规范强度和 SU ID 仍由程序生成，不属于模型输出字段。
"""

from __future__ import annotations

import json


def _object(properties: dict) -> dict:
    """所有字段显式出现，并拒绝模型擅自扩展输出协议。"""
    return {"type": "object", "properties": properties,
            "required": list(properties), "additionalProperties": False}


_TEXT = {"type": "string"}
_STRINGS = {"type": "array", "items": _TEXT}
_NODE = {"$ref": "#/$defs/requirement"}
REQUIREMENT_SCHEMA = _object({
    "semantic_units": {"type": "array", "items": _object({
        "requirement": _NODE,
        "semantic_review": _object({"rationale": _STRINGS, "ambiguities": _STRINGS}),
        "used_context_ids": _STRINGS,
    })},
})
REQUIREMENT_SCHEMA["$defs"] = {"requirement": {"anyOf": [
    _object({"kind": {"type": "string", "enum": ["atom"]}, "text": _TEXT}),
    _object({"kind": {"type": "string", "enum": ["all", "choice", "sequence"]},
             "items": {"type": "array", "items": _NODE, "minItems": 2}}),
    _object({"kind": {"type": "string", "enum": ["if"]}, "condition": _TEXT, "body": _NODE}),
]}}


def read_json(content: str):
    """拒绝重复键和非 JSON 数值，避免解析过程中静默覆盖内容。"""
    def pairs(items):
        value = {}
        for key, item in items:
            if key in value:
                raise ValueError(f"duplicate JSON key: {key}")
            value[key] = item
        return value

    def invalid_constant(value):
        raise ValueError(f"invalid JSON constant: {value}")

    return json.loads(content, object_pairs_hook=pairs, parse_constant=invalid_constant)


def _keys(value, expected: set[str], path: str) -> None:
    if not isinstance(value, dict) or set(value) != expected:
        raise ValueError(f"{path}: expected exactly {sorted(expected)}")


def _text(value, path: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{path}: expected nonempty text")


def _strings(value, path: str) -> None:
    if not isinstance(value, list):
        raise ValueError(f"{path}: expected a list")
    for index, item in enumerate(value):
        _text(item, f"{path}/{index}")


def validate_requirement(node, path="requirement") -> None:
    """递归检查五种节点；不展平、不重排、不对原文执行逻辑化简。"""
    if not isinstance(node, dict):
        raise ValueError(f"{path}: expected an object")
    kind = node.get("kind")
    if kind == "atom":
        _keys(node, {"kind", "text"}, path)
        _text(node["text"], path + "/text")
    elif kind in ("all", "choice", "sequence"):
        _keys(node, {"kind", "items"}, path)
        if not isinstance(node["items"], list) or len(node["items"]) < 2:
            raise ValueError(f"{path}/items: a group requires at least two items")
        for index, child in enumerate(node["items"]):
            validate_requirement(child, f"{path}/items/{index}")
    elif kind == "if":
        _keys(node, {"kind", "condition", "body"}, path)
        _text(node["condition"], path + "/condition")
        validate_requirement(node["body"], path + "/body")
    else:
        raise ValueError(f"{path}: unknown requirement kind")


def parse_requirement_output(content: str) -> dict:
    """服务端 Schema 不替代本地检查；合法空提取与请求失败分开记录。"""
    payload = read_json(content)
    _keys(payload, {"semantic_units"}, "$")
    if not isinstance(payload["semantic_units"], list):
        raise ValueError("semantic_units: expected a list")
    for index, unit in enumerate(payload["semantic_units"]):
        path = f"semantic_units/{index}"
        _keys(unit, {"requirement", "semantic_review", "used_context_ids"}, path)
        validate_requirement(unit["requirement"], path + "/requirement")
        review = unit["semantic_review"]
        _keys(review, {"rationale", "ambiguities"}, path + "/semantic_review")
        for field in ("rationale", "ambiguities"):
            _strings(review[field], path + "/semantic_review/" + field)
        _strings(unit["used_context_ids"], path + "/used_context_ids")
        if len(unit["used_context_ids"]) != len(set(unit["used_context_ids"])):
            raise ValueError(f"{path}/used_context_ids: duplicate context ID")
    return payload
