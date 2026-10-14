#!/usr/bin/env python3
"""重跑一个已成功的 S2 Anchor，并把替换结果写入新的完整批次。"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
from typing import Sequence


# 源码目录包含连字符；脚本显式加入共享、Agent 与预处理模块目录。
_PROJECT_ROOT = Path(__file__).resolve().parents[1]
_SHARED_SRC_DIR = _PROJECT_ROOT / "src"
_EXTRACT_AGENT_DIR = _PROJECT_ROOT / "src" / "extract-agent"
_PREPROCESSOR_DIR = _PROJECT_ROOT / "src" / "rfc-preprocessor"
for source_dir in (_SHARED_SRC_DIR, _EXTRACT_AGENT_DIR, _PREPROCESSOR_DIR):
    if str(source_dir) not in sys.path:
        sys.path.insert(0, str(source_dir))


from extraction_agent import (  # noqa: E402
    ExtractionAgent,
    ExtractionAgentError,
    ExtractionResult,
)
from graph_loader import load_graph_json  # noqa: E402
from llm_backend import LLMBackendError, load_llm_backend  # noqa: E402
from retrieval_tools import GraphRetriever  # noqa: E402
from retry_failed_extractions import _load_batch_payload  # noqa: E402
from run_extraction_batch import (  # noqa: E402
    _record_success,
    _refresh_statistics,
    _write_checkpoint,
)


JsonObject = dict[str, object]


def rerun_successful_anchor(
    graph_json_path: Path,
    input_batch_path: Path,
    output_batch_path: Path,
    anchor_id: str,
    config_path: Path,
    *,
    provider: str | None,
    max_rounds: int,
) -> tuple[JsonObject, ExtractionResult]:
    """重跑一个成功 Anchor，并在独立输出中原位替换其批次记录。"""

    # 所有路径约束都在模型调用前检查，且绝不覆盖原始或已有实验结果。
    for label, path in (
        ("graph JSON", graph_json_path),
        ("input S2 JSON", input_batch_path),
        ("LLM config", config_path),
    ):
        if not path.is_file():
            raise ValueError(f"{label} does not exist: {path}")
    if input_batch_path == output_batch_path:
        raise ValueError("input and output S2 JSON paths must be different")
    if output_batch_path.exists():
        raise ValueError(f"output already exists: {output_batch_path}")
    if not output_batch_path.parent.is_dir():
        raise ValueError(
            f"output directory does not exist: {output_batch_path.parent}"
        )

    # 只替换 completed 批次中已经成功的 Anchor；失败项使用原有 retry 脚本。
    payload = _load_batch_payload(input_batch_path)
    if payload.get("status") != "completed":
        raise ValueError("input S2 batch status must be completed")
    anchor_runs = payload["anchor_runs"]
    semantic_units = payload["semantic_units"]
    failed_anchors = payload["failed_anchors"]
    assert isinstance(anchor_runs, list)
    assert isinstance(semantic_units, list)
    assert isinstance(failed_anchors, list)
    if any(
        isinstance(item, dict) and item.get("anchor_id") == anchor_id
        for item in failed_anchors
    ):
        raise ValueError(
            f"anchor is failed; use retry_failed_extractions.py: {anchor_id}"
        )

    # 成功记录必须唯一，并提供要删除的精确 SemanticUnit ID 集合。
    matching_runs = [
        (index, run)
        for index, run in enumerate(anchor_runs)
        if isinstance(run, dict) and run.get("anchor_id") == anchor_id
    ]
    if len(matching_runs) != 1:
        raise ValueError(
            f"anchor must have exactly one successful run: {anchor_id}"
        )
    run_index, old_run = matching_runs[0]
    old_unit_ids = old_run.get("semantic_unit_ids")
    if not isinstance(old_unit_ids, list) or not all(
        isinstance(unit_id, str) for unit_id in old_unit_ids
    ):
        raise ValueError(f"successful run has invalid semantic_unit_ids: {anchor_id}")
    existing_unit_ids = {
        unit.get("semantic_unit_id")
        for unit in semantic_units
        if isinstance(unit, dict)
    }
    if not set(old_unit_ids).issubset(existing_unit_ids):
        raise ValueError(f"successful run references missing SemanticUnits: {anchor_id}")

    # Anchor 与目标文档身份以原图为准，不信任命令行拼接的临时结构。
    graph = load_graph_json(graph_json_path)
    anchor = graph.anchors.get(anchor_id)
    if anchor is None:
        raise ValueError(f"anchor is not in graph: {anchor_id}")
    document_id = payload["document_id"]
    assert isinstance(document_id, str)
    if graph.blocks[anchor.block_id].document_id != document_id:
        raise ValueError(f"anchor is outside target document {document_id}: {anchor_id}")

    # Backend 和新结果先完整生成；成功前不会创建输出文件或改变原始批次。
    backend = load_llm_backend(config_path, provider=provider)
    result = ExtractionAgent(
        backend=backend,
        retriever=GraphRetriever(graph),
        max_rounds=max_rounds,
    ).extract(anchor)

    # 原 run 之前声明的单元数量就是新 SemanticUnit 的稳定插入位置。
    insertion_index = sum(
        len(run["semantic_unit_ids"])
        for run in anchor_runs[:run_index]
        if isinstance(run, dict) and isinstance(run.get("semantic_unit_ids"), list)
    )
    anchor_runs.pop(run_index)
    old_unit_id_set = set(old_unit_ids)
    semantic_units[:] = [
        unit
        for unit in semantic_units
        if isinstance(unit, dict)
        and unit.get("semantic_unit_id") not in old_unit_id_set
    ]

    # 复用全量批处理逻辑生成新 provenance 和 run，再恢复原相对顺序。
    retained_unit_count = len(semantic_units)
    _record_success(payload, anchor_id, result)
    new_units = semantic_units[retained_unit_count:]
    del semantic_units[retained_unit_count:]
    new_run = anchor_runs.pop()
    semantic_units[insertion_index:insertion_index] = new_units
    anchor_runs.insert(run_index, new_run)

    # 新文件记录来源后重新推导全部统计，并使用现有原子写入函数落盘。
    payload["rerun_source"] = str(input_batch_path)
    payload["rerun_anchor_id"] = anchor_id
    payload["status"] = "completed"
    _refresh_statistics(payload)
    _write_checkpoint(output_batch_path, payload)
    return payload, result


def _build_argument_parser() -> argparse.ArgumentParser:
    """定义成功 Anchor 重跑和安全替换的命令行参数。"""

    # 位置参数明确区分图、旧批次、新批次和目标 Anchor。
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("graph_json", type=Path, help="DocumentGraph JSON")
    parser.add_argument("input_batch_json", type=Path, help="原始完整 S2 JSON")
    parser.add_argument("output_batch_json", type=Path, help="替换后的新 S2 JSON")
    parser.add_argument("anchor_id", help="要重新提取的成功 Anchor ID")
    parser.add_argument("--config", required=True, type=Path, help="LLM TOML 配置")
    parser.add_argument("--provider", help="覆盖配置中的 provider")
    parser.add_argument("--max-rounds", type=int, default=8, help="最大模型响应轮数")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """执行单 Anchor 重跑，并报告新批次的最终统计。"""

    # 参数错误、Agent 错误和 backend 错误统一变成简洁非零退出状态。
    args = _build_argument_parser().parse_args(argv)
    if args.max_rounds < 1:
        print("error: max rounds must be at least 1", file=sys.stderr)
        return 1
    try:
        payload, result = rerun_successful_anchor(
            args.graph_json.resolve(),
            args.input_batch_json.resolve(),
            args.output_batch_json.resolve(),
            args.anchor_id,
            args.config.resolve(),
            provider=args.provider,
            max_rounds=args.max_rounds,
        )
    except (OSError, ValueError, ExtractionAgentError, LLMBackendError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1

    # 汇总同时显示本轮成本和替换后完整批次规模。
    statistics = payload["statistics"]
    assert isinstance(statistics, dict)
    print(
        "anchor rerun completed: "
        f"anchor={args.anchor_id} "
        f"units={len(result.semantic_units)} "
        f"rounds={result.rounds} "
        f"tool_calls={result.tool_call_count} "
        f"batch_units={statistics['semantic_unit_count']} "
        f"output={args.output_batch_json.resolve()}",
        file=sys.stderr,
    )
    return 0


# 导入脚本不会调用模型，只有直接执行时才运行命令行入口。
if __name__ == "__main__":
    raise SystemExit(main())
