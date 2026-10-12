#!/usr/bin/env python3
"""统计 S2 批次中 Anchor 任务的上下文检索与实际采用情况。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Sequence


def analyze_context_usage(batch_json_path: Path) -> dict[str, object]:
    """读取一份 S2 JSON，并返回以 Anchor 为单位的上下文使用统计。"""

    # Evaluation 只消费已有实验产物，不加载图或重新执行任何 Agent。
    payload = json.loads(batch_json_path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("S2 batch JSON root must be an object")
    if payload.get("stage") != "S2":
        raise ValueError(f"expected stage='S2', got {payload.get('stage')!r}")

    anchor_runs = _object_list(payload, "anchor_runs")
    failed_anchors = _object_list(payload, "failed_anchors")
    semantic_units = _object_list(payload, "semantic_units")
    statistics = payload.get("statistics")
    if not isinstance(statistics, dict):
        raise ValueError("statistics must be an object")

    # 一个 anchor_run 对应一个成功的 Anchor extraction task，而非一个 Unit。
    all_anchor_ids: set[str] = set()
    retrieval_anchor_ids: list[str] = []
    used_context_anchor_ids: list[str] = []
    retrieved_but_unused_anchor_ids: list[str] = []
    no_retrieval_anchor_ids: list[str] = []
    total_tool_calls = 0

    for index, run in enumerate(anchor_runs):
        anchor_id = _required_string(run, "anchor_id", f"anchor_runs[{index}]")
        if anchor_id in all_anchor_ids:
            raise ValueError(f"duplicate successful anchor ID: {anchor_id}")
        all_anchor_ids.add(anchor_id)

        # tool_call_count 表示该任务是否主动请求过任何确定性上下文工具。
        tool_call_count = run.get("tool_call_count")
        if (
            not isinstance(tool_call_count, int)
            or isinstance(tool_call_count, bool)
            or tool_call_count < 0
        ):
            raise ValueError(
                f"anchor_runs[{index}].tool_call_count "
                "must be a non-negative integer"
            )
        total_tool_calls += tool_call_count

        # used_context_ids 非空表示检索内容最终进入至少一个 SemanticUnit。
        used_context_ids = run.get("used_context_ids")
        if not isinstance(used_context_ids, list) or not all(
            isinstance(item, str) and item for item in used_context_ids
        ):
            raise ValueError(
                f"anchor_runs[{index}].used_context_ids "
                "must be a list of non-empty strings"
            )

        if tool_call_count > 0:
            retrieval_anchor_ids.append(anchor_id)
            if used_context_ids:
                used_context_anchor_ids.append(anchor_id)
            else:
                retrieved_but_unused_anchor_ids.append(anchor_id)
        else:
            no_retrieval_anchor_ids.append(anchor_id)
            if used_context_ids:
                raise ValueError(
                    f"anchor {anchor_id} uses context without a tool call"
                )

    # 失败任务不进入上下文使用率分母，因为其检索决策没有最终有效结果。
    failed_anchor_ids: list[str] = []
    for index, failure in enumerate(failed_anchors):
        anchor_id = _required_string(
            failure,
            "anchor_id",
            f"failed_anchors[{index}]",
        )
        if anchor_id in all_anchor_ids:
            raise ValueError(
                f"anchor appears as both successful and failed: {anchor_id}"
            )
        if anchor_id in failed_anchor_ids:
            raise ValueError(f"duplicate failed anchor ID: {anchor_id}")
        failed_anchor_ids.append(anchor_id)

    successful_count = len(anchor_runs)
    failed_count = len(failed_anchors)
    processed_count = successful_count + failed_count
    candidate_count = statistics.get("candidate_anchor_count")
    if not isinstance(candidate_count, int) or isinstance(candidate_count, bool):
        raise ValueError("statistics.candidate_anchor_count must be an integer")
    if processed_count > candidate_count:
        raise ValueError("processed Anchor count exceeds candidate Anchor count")

    # Ambiguity 同时按 Anchor、SemanticUnit 和具体条目计数，避免混淆口径。
    ambiguous_anchor_ids: list[str] = []
    ambiguous_anchor_id_set: set[str] = set()
    ambiguous_semantic_unit_ids: list[str] = []
    ambiguity_entry_count = 0
    for index, unit in enumerate(semantic_units):
        location = f"semantic_units[{index}]"
        semantic_unit_id = _required_string(
            unit,
            "semantic_unit_id",
            location,
        )
        provenance = unit.get("provenance")
        if not isinstance(provenance, dict):
            raise ValueError(f"{location}.provenance must be an object")
        anchor_id = _required_string(
            provenance,
            "anchor_id",
            f"{location}.provenance",
        )
        if anchor_id not in all_anchor_ids:
            raise ValueError(
                f"{location} refers to a non-successful anchor: {anchor_id}"
            )

        semantic_review = unit.get("semantic_review")
        if not isinstance(semantic_review, dict):
            raise ValueError(f"{location}.semantic_review must be an object")
        ambiguities = semantic_review.get("ambiguities")
        if not isinstance(ambiguities, list) or not all(
            isinstance(item, str) and item for item in ambiguities
        ):
            raise ValueError(
                f"{location}.semantic_review.ambiguities "
                "must be a list of non-empty strings"
            )

        if ambiguities:
            ambiguous_semantic_unit_ids.append(semantic_unit_id)
            ambiguity_entry_count += len(ambiguities)
            if anchor_id not in ambiguous_anchor_id_set:
                ambiguous_anchor_id_set.add(anchor_id)
                ambiguous_anchor_ids.append(anchor_id)

    # 同时返回计数、比例和 ID 集合，供终端报告与后续论文制表复用。
    return {
        "source": str(batch_json_path),
        "document_id": payload.get("document_id"),
        "batch_status": payload.get("status"),
        "candidate_anchor_count": candidate_count,
        "processed_anchor_count": processed_count,
        "successful_anchor_count": successful_count,
        "failed_anchor_count": failed_count,
        "semantic_unit_count": len(semantic_units),
        "retrieval_anchor_count": len(retrieval_anchor_ids),
        "retrieval_anchor_rate": _rate(
            len(retrieval_anchor_ids), successful_count
        ),
        "used_context_anchor_count": len(used_context_anchor_ids),
        "used_context_anchor_rate": _rate(
            len(used_context_anchor_ids), successful_count
        ),
        "retrieved_but_unused_anchor_count": len(
            retrieved_but_unused_anchor_ids
        ),
        "no_retrieval_anchor_count": len(no_retrieval_anchor_ids),
        "total_tool_call_count": total_tool_calls,
        "ambiguous_anchor_count": len(ambiguous_anchor_ids),
        "ambiguous_anchor_rate": _rate(
            len(ambiguous_anchor_ids), successful_count
        ),
        "ambiguous_semantic_unit_count": len(ambiguous_semantic_unit_ids),
        "ambiguous_semantic_unit_rate": _rate(
            len(ambiguous_semantic_unit_ids), len(semantic_units)
        ),
        "ambiguity_entry_count": ambiguity_entry_count,
        "retrieval_anchor_ids": retrieval_anchor_ids,
        "used_context_anchor_ids": used_context_anchor_ids,
        "retrieved_but_unused_anchor_ids": retrieved_but_unused_anchor_ids,
        "no_retrieval_anchor_ids": no_retrieval_anchor_ids,
        "failed_anchor_ids": failed_anchor_ids,
        "ambiguous_anchor_ids": ambiguous_anchor_ids,
        "ambiguous_semantic_unit_ids": ambiguous_semantic_unit_ids,
    }


def _object_list(payload: dict[str, object], field: str) -> list[dict[str, object]]:
    """读取由 JSON object 组成的必需列表字段。"""

    value = payload.get(field)
    if not isinstance(value, list) or not all(
        isinstance(item, dict) for item in value
    ):
        raise ValueError(f"{field} must be a list of objects")
    return value


def _required_string(
    payload: dict[str, object],
    field: str,
    location: str,
) -> str:
    """读取一项非空字符串，错误中保留其 JSON 位置。"""

    value = payload.get(field)
    if not isinstance(value, str) or not value:
        raise ValueError(f"{location}.{field} must be a non-empty string")
    return value


def _rate(count: int, total: int) -> float:
    """计算百分比；空批次使用 0，避免 evaluation 脚本除零。"""

    return count / total * 100 if total else 0.0


def _print_report(analysis: dict[str, object], *, show_anchors: bool) -> None:
    """把统计结果打印为适合实验检查的简洁文本。"""

    print("RFC S2 Context Usage Analysis")
    print(f"source: {analysis['source']}")
    print(f"document: {analysis['document_id']}")
    print(f"batch status: {analysis['batch_status']}")
    print(f"candidate anchors: {analysis['candidate_anchor_count']}")
    print(f"processed anchors: {analysis['processed_anchor_count']}")
    print(f"successful anchors: {analysis['successful_anchor_count']}")
    print(f"failed anchors: {analysis['failed_anchor_count']}")
    print(
        "anchors invoking context tools: "
        f"{analysis['retrieval_anchor_count']} / "
        f"{analysis['successful_anchor_count']} "
        f"({analysis['retrieval_anchor_rate']:.2f}%)"
    )
    print(
        "anchors using retrieved context: "
        f"{analysis['used_context_anchor_count']} / "
        f"{analysis['successful_anchor_count']} "
        f"({analysis['used_context_anchor_rate']:.2f}%)"
    )
    print(
        "anchors retrieving but not using context: "
        f"{analysis['retrieved_but_unused_anchor_count']}"
    )
    print(f"anchors without retrieval: {analysis['no_retrieval_anchor_count']}")
    print(f"total context tool calls: {analysis['total_tool_call_count']}")
    print(
        "anchors with ambiguities: "
        f"{analysis['ambiguous_anchor_count']} / "
        f"{analysis['successful_anchor_count']} "
        f"({analysis['ambiguous_anchor_rate']:.2f}%)"
    )
    print(
        "semantic units with ambiguities: "
        f"{analysis['ambiguous_semantic_unit_count']} / "
        f"{analysis['semantic_unit_count']} "
        f"({analysis['ambiguous_semantic_unit_rate']:.2f}%)"
    )
    print(f"total ambiguity entries: {analysis['ambiguity_entry_count']}")

    # Anchor 列表默认隐藏，避免全量实验的普通输出过长。
    if show_anchors:
        for label, field in (
            ("retrieval anchors", "retrieval_anchor_ids"),
            ("used-context anchors", "used_context_anchor_ids"),
            ("retrieved-but-unused anchors", "retrieved_but_unused_anchor_ids"),
            ("ambiguous anchors", "ambiguous_anchor_ids"),
            ("failed anchors", "failed_anchor_ids"),
        ):
            print(f"\n{label}:")
            identifiers = analysis[field]
            if identifiers:
                for identifier in identifiers:
                    print(f"  {identifier}")
            else:
                print("  (none)")


def _build_argument_parser() -> argparse.ArgumentParser:
    """定义上下文使用分析脚本的命令行参数。"""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "batch_json",
        type=Path,
        help="run_extraction_batch.py 生成的 S2 JSON",
    )
    parser.add_argument(
        "--show-anchors",
        action="store_true",
        help="在汇总统计后列出各类别的 Anchor ID",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """加载实验结果并打印上下文使用统计。"""

    args = _build_argument_parser().parse_args(argv)
    if not args.batch_json.is_file():
        print(f"error: S2 JSON does not exist: {args.batch_json}", file=sys.stderr)
        return 1

    # 文件读取、JSON 解析和结构不一致都转换成清晰的 evaluation 错误。
    try:
        analysis = analyze_context_usage(args.batch_json.resolve())
    except (OSError, json.JSONDecodeError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1

    _print_report(analysis, show_anchors=args.show_anchors)
    return 0


# 导入模块只暴露分析函数，直接执行时才读取命令行中的实验文件。
if __name__ == "__main__":
    raise SystemExit(main())
