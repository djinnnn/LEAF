#!/usr/bin/env python3
"""按 anchor 对齐旧 S2 与 S2-v2，生成供人工审查的 JSON，不自动评价语义质量。"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys


_ROOT = Path(__file__).resolve().parents[2]
for directory in (_ROOT / "src/rfc-preprocessor", _ROOT / "src/s2-v2"):
    sys.path.insert(0, str(directory))

from graph_loader import load_graph_json  # noqa: E402
from requirement_output import read_json  # noqa: E402


def _index(payload: dict) -> dict:
    """没有记录不等于失败，成功返回零个 SU 也不等于没有运行。"""
    if not isinstance(payload, dict) or payload.get("stage") != "S2":
        raise ValueError("both inputs must be S2 artifacts")
    indexed = {}

    def row(anchor_id):
        if not isinstance(anchor_id, str) or not anchor_id:
            raise ValueError("missing anchor ID")
        return indexed.setdefault(anchor_id, {"status": "not_recorded", "units": [], "run": None})

    seen_units = set()
    for unit in payload.get("semantic_units", []):
        unit_id = unit["semantic_unit_id"]
        if unit_id in seen_units:
            raise ValueError(f"duplicate semantic_unit_id: {unit_id}")
        seen_units.add(unit_id)
        entry = row(unit["provenance"]["anchor_id"])
        entry["units"].append(unit)
        entry["status"] = "success_without_run_metadata"
    for run in payload.get("anchor_runs", []):
        entry = row(run["anchor_id"])
        if entry["run"] is not None:
            raise ValueError(f"duplicate anchor run: {run['anchor_id']}")
        entry["run"] = {key: run[key] for key in (
            "model", "rounds", "tool_call_count", "retrieved_context_ids", "used_context_ids", "error_type"
        ) if key in run}
        entry["status"] = run.get("status", "success")
    for failure in payload.get("failed_anchors", []):
        entry = row(failure["anchor_id"])
        if entry["units"] or entry["status"] in ("success", "success_without_run_metadata"):
            raise ValueError("artifact contains both success and failure for one anchor")
        entry["status"] = "failed"
    for anchor_id in payload.get("requested_anchor_ids", []):
        entry = row(anchor_id)
        if entry["status"] == "not_recorded":
            entry["status"] = "not_run"
    return indexed


def compare(baseline: dict, candidate: dict, graph, anchor_ids=None) -> dict:
    """只使用 anchor 作为配对键；SU 数量变化不是自动加分或扣分项。"""
    old, new = _index(baseline), _index(candidate)
    if baseline.get("document_id") != candidate.get("document_id"):
        raise ValueError("document_id differs between baseline and candidate")
    if baseline.get("schema_version") != 1 or candidate.get("schema_version") != 2:
        raise ValueError("expected original S2 schema 1 and experimental S2 schema 2")
    if candidate.get("representation") != "requirement_tree":
        raise ValueError("candidate is not a requirement_tree artifact")
    selected = set(old) | set(new) if anchor_ids is None else set(anchor_ids)
    if anchor_ids is not None and (not anchor_ids or len(anchor_ids) != len(selected)):
        raise ValueError("anchor filter must be nonempty and unique")
    if selected - (set(old) | set(new)) or selected - set(graph.anchors):
        raise ValueError("comparison contains anchors absent from artifacts or graph")
    pairs = []
    for anchor_id, anchor in graph.anchors.items():
        if anchor_id not in selected:
            continue
        block = graph.blocks[anchor.block_id]
        if block.document_id != candidate["document_id"]:
            raise ValueError("anchor belongs to a different document")
        missing = {"status": "not_recorded", "units": [], "run": None}
        left, right = old.get(anchor_id, missing), new.get(anchor_id, missing)
        for entry in (left, right):
            for unit in entry["units"]:
                source = unit["provenance"]
                if source["source_block_id"] != block.id or source["normative_keyword"] != anchor.keyword.value:
                    raise ValueError(f"source metadata differs from graph: {anchor_id}")
        pairs.append({"anchor_id": anchor_id,
                      "target": {"normative_keyword": anchor.keyword.value,
                                 "start_offset": anchor.start_offset, "end_offset": anchor.end_offset,
                                 "block_id": block.id, "text": block.text},
                      "baseline": left, "candidate": right})
    success = {"success", "success_without_run_metadata"}
    paired = [row for row in pairs if row["baseline"]["status"] in success and row["candidate"]["status"] in success]
    mismatched_models = sum(
        bool((row["baseline"]["run"] or {}).get("model"))
        and bool((row["candidate"]["run"] or {}).get("model"))
        and row["baseline"]["run"]["model"] != row["candidate"]["run"]["model"] for row in paired)
    return {
        "document_id": candidate["document_id"],
        "summary": {"anchor_count": len(pairs), "paired_success_count": len(paired),
                    "paired_model_mismatch_count": mismatched_models,
                    "baseline_unit_count": sum(len(row["baseline"]["units"]) for row in pairs),
                    "candidate_unit_count": sum(len(row["candidate"]["units"]) for row in pairs)},
        "review_criteria": ["目标 anchor 对齐", "限定/例外/数量/时序覆盖", "条件和规范强度作用范围",
                            "无依据推断", "后续组合可用性"],
        "limitations": [
            "此报告不提供自动语义评分；成功和 validated 只表示运行及结构校验通过。",
            "相同图和工具不保证检索到相同上下文；这是提取方案整体比较，不是结构的单变量实验。",
            "旧产物可能缺少 prompt、图快照哈希和失败调用成本；缺失信息不能按零处理。",
            "来源路径/关键词匹配不证明语义内容正确；需对照完整 block 与相关检索证据审查。",
        ],
        "pairs": pairs,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--graph", type=Path, required=True, help="两版使用的来源图")
    parser.add_argument("--anchor-id", action="append", help="可选；默认对齐两版记录的并集")
    parser.add_argument("--output", type=Path, required=True, help="新的 JSON 对照文件")
    args = parser.parse_args(argv)
    try:
        baseline = read_json(args.baseline.read_text(encoding="utf-8"))
        candidate = read_json(args.candidate.read_text(encoding="utf-8"))
        graph = load_graph_json(args.graph)
        report = compare(baseline, candidate, graph, args.anchor_id)
        digest = hashlib.sha256(args.graph.read_bytes()).hexdigest()
        checks = {}
        for label, payload in (("baseline", baseline), ("candidate", candidate)):
            saved = payload.get("source_graph_sha256")
            if saved is not None and saved != digest:
                raise ValueError(f"{label} graph hash differs from supplied graph")
            checks[label] = "hash_verified" if saved is not None else "no_recorded_hash"
        report["graph_verification"] = checks
        report["inputs"] = {"baseline": str(args.baseline.resolve()), "candidate": str(args.candidate.resolve()),
                            "graph": str(args.graph.resolve())}
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as stream:
            json.dump(report, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
    except (ValueError, OSError, KeyError, TypeError) as error:
        print(f"无法生成对照：{error}", file=sys.stderr)
        return 1
    print(f"已生成 {len(report['pairs'])} 个 anchor 的对照：{args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
