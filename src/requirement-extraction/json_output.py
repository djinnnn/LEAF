"""Strict JSON and schema helpers for the current structured requirement format."""
import json

def _object(properties: dict) -> dict:
    """所有字段显式出现，并拒绝模型擅自扩展输出协议。"""
    return {"type": "object", "properties": properties,
            "required": list(properties), "additionalProperties": False}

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
