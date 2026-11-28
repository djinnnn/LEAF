"""section 候选的结构、作用域、occurrence 覆盖及证据校验。"""

import json
import math
from pathlib import Path

from jsonschema import Draft202012Validator

from json_output import read_json
from structured_requirement import _child_path, resolve_requirement_path, validate_evidence_and_issues
from .request_assembly import stage_entry_schema


CONTRACTS = Path(__file__).resolve().parents[1] / "contracts"
OUTPUT_SCHEMA = json.loads((CONTRACTS / "output.schema.json").read_text(encoding="utf-8"))
_STAGE_SCHEMA = json.loads((CONTRACTS / "stage.schema.json").read_text(encoding="utf-8"))
CONTEXT_REQUEST_SCHEMA = stage_entry_schema(_STAGE_SCHEMA, "contextRequest")
GROUNDING_SCHEMA = stage_entry_schema(_STAGE_SCHEMA, "groundingReport")
REVIEW_SCHEMA = stage_entry_schema(_STAGE_SCHEMA, "reviewReport")
_GROUNDING_VALIDATOR = Draft202012Validator(GROUNDING_SCHEMA)
_PACKAGE_VALIDATOR = Draft202012Validator(stage_entry_schema(_STAGE_SCHEMA, "contextPackage"))
_DELIVERY_VALIDATOR = Draft202012Validator(stage_entry_schema(_STAGE_SCHEMA, "contextDelivery"))
_REVIEW_VALIDATOR = Draft202012Validator(REVIEW_SCHEMA)
_OUTPUT_VALIDATOR = Draft202012Validator(OUTPUT_SCHEMA)
_REQUEST_VALIDATOR = Draft202012Validator(CONTEXT_REQUEST_SCHEMA)


def validate_context_request(request, *, sources):
    """请求只能引用本次实际提供的正文。"""
    _REQUEST_VALIDATOR.validate(request)
    for need in request["needs"]:
        source = sources.get(need["source_id"])
        if source is None or " ".join(need["quote"].split()) not in " ".join(source.split()):
            raise ValueError("ContextNeed quote must occur in a supplied source block")


def parse_grounding_report(content, *, need_ids, sources):
    report = read_json(content)
    _GROUNDING_VALIDATOR.validate(report)
    rows = {}
    for row in report["results"]:
        key = row["need_id"]
        if key in rows or key not in need_ids:
            raise ValueError(f"unexpected or duplicate need ID: {key}")
        if set(row["block_ids"]) - sources.keys():
            raise ValueError("grounding report refers to unread blocks")
        rows[key] = row
    return rows


def validate_context_package(package, *, sources, needs):
    _PACKAGE_VALIDATOR.validate(package)
    blocks = package["blocks"]
    if len(blocks) != len(sources) or {b["id"]: b["text"] for b in blocks} != sources:
        raise ValueError("context package does not match the supplied source snapshot")
    results = package["results"]
    if len(results) != len(needs) or {r["need_id"]: r["need"] for r in results} != needs:
        raise ValueError("context package does not match assigned needs")
    if any(set(row["block_ids"]) - sources.keys() for row in results):
        raise ValueError("context package cites unread blocks")


def validate_context_delivery(delivery, *, visible, sources):
    """校验新增正文和结果引用；visible 仅含此前投递给本会话的正文。"""
    _DELIVERY_VALIDATOR.validate(delivery)
    new = {}
    for block in delivery["new_blocks"]:
        key, text = block["id"], block["text"]
        if key in visible or key in new or sources.get(key) != text:
            raise ValueError(f"duplicate or unverified delivery block: {key}")
        new[key] = text
    for row in delivery["results"]:
        for key in (row["need"]["source_id"], *row["block_ids"]):
            if key not in visible and key not in new:
                raise ValueError(f"context result refers to an undelivered block: {key}")
    return new


def parse_review(content, *, candidate, sources):
    report = read_json(content)
    _REVIEW_VALIDATOR.validate(report)
    if report["needs"]:
        validate_context_request({"needs": report["needs"]}, sources=sources)
    for issue in report["issues"]:
        path = issue["target_path"]
        if path != "/semantic_units":
            _, _, index, remainder = path.split("/", 3)
            if int(index) >= len(candidate["semantic_units"]):
                raise ValueError(f"review path does not exist: {path}")
            resolve_requirement_path(candidate["semantic_units"][int(index)], "/" + remainder)
        for citation in issue["evidence"]:
            source = sources.get(citation["source_id"])
            if source is None or " ".join(citation["quote"].split()) not in " ".join(source.split()):
                raise ValueError("review quote must occur in a supplied source block")
    if report["decision"] == "ACCEPT" and any(unit["issues"] for unit in candidate["semantic_units"]):
        raise ValueError("ACCEPT requires empty candidate issues")
    return report


def _assemble_candidate_envelope(payload):
    """仅移动 requirement 根部错放的单元字段；冲突和缺失由 Schema 报错。"""
    units = payload.get("semantic_units") if isinstance(payload, dict) else None
    if not isinstance(units, list):
        return
    for unit in units:
        requirement = unit.get("requirement") if isinstance(unit, dict) else None
        if isinstance(requirement, dict):
            for field in ("evidence", "issues"):
                if field in requirement and field not in unit:
                    unit[field] = requirement.pop(field)


def parse_candidate(content, *, sources, anchors, assemble_envelope=False):
    """解析完整 section 候选，逐个单元建立独立环境并核对整个目标集合。"""
    payload = read_json(content)
    if assemble_envelope:
        _assemble_candidate_envelope(payload)
    _OUTPUT_VALIDATOR.validate(payload)
    anchor_ids = [anchor["id"] for anchor in anchors]
    expected = set(anchor_ids)
    if not expected or len(expected) != len(anchor_ids):
        raise ValueError("expected a nonempty set of unique target anchors")
    seen = set()

    for candidate in payload["semantic_units"]:
        opaque = _validate_requirement(candidate["requirement"], expected, seen)
        validate_evidence_and_issues(candidate, sources=sources, opaque=opaque)
    missing = expected - seen
    if missing:
        raise ValueError(f"missing target anchors: {sorted(missing)}")
    return payload


def _validate_requirement(requirement, expected, seen):
    """Schema 已检查节点形状，此处检查绑定和规范层与内容层的位置关系。"""
    opaque = {}

    def visit(node, env, path, normative):
        kind = node["kind"]
        if normative and not (
            kind in ("scope", "quantify")
            or (kind == "op" and node["name"] in ("norm", "all", "when"))
        ):
            raise ValueError(f"{path}: normative branch must lead to norm")

        if kind == "ref":
            if node["name"] not in env:
                raise ValueError(f"{path}: unbound reference {node['name']!r}")
        elif kind == "value":
            value = node["value"]
            if isinstance(value, float) and not math.isfinite(value):
                raise ValueError(f"{path}: expected a finite JSON scalar")
        elif kind == "opaque":
            opaque[path] = node["text"]
        elif kind == "field":
            visit(node["owner"], env, path + "/owner", False)
        elif kind == "scope":
            bindings = set(node["bindings"])
            if bindings & env:
                raise ValueError(f"{path}: variable shadowing is not allowed")
            local = env | bindings
            for index, fact in enumerate(node["context"]):
                visit(fact, local, f"{path}/context/{index}", False)
            visit(node["body"], local, path + "/body", normative)
        elif kind == "quantify":
            name = node["variable"]["name"]
            if name in env:
                raise ValueError(f"{path}: variable shadowing is not allowed")
            local = env | {name}
            if node["restriction"] is not None:
                visit(node["restriction"], local, path + "/restriction", False)
            visit(node["body"], local, path + "/body", normative)
        elif kind == "op" and node["name"] == "norm":
            if not normative:
                raise ValueError(f"{path}: norm is not allowed in this position")
            anchor_id = node["anchor_id"]
            if anchor_id not in expected:
                raise ValueError(f"{path}: unknown target anchor {anchor_id!r}")
            if anchor_id in seen:
                raise ValueError(f"{path}: duplicate target anchor {anchor_id!r}")
            seen.add(anchor_id)
            visit(node["args"]["body"], env, path + "/args/body", False)
        else:
            # 剩余节点均为 call 或普通 op，只有外层 all/when 传递规范位置。
            for role, value in node["args"].items():
                child_path = _child_path(path + "/args", role)
                child_normative = normative and (
                    (node["name"] == "all" and role == "items")
                    or (node["name"] == "when" and role == "body")
                )
                if isinstance(value, list):
                    for index, item in enumerate(value):
                        visit(item, env, f"{child_path}/{index}", child_normative)
                else:
                    visit(value, env, child_path, child_normative)

    visit(requirement, set(), "/requirement", True)
    return opaque
