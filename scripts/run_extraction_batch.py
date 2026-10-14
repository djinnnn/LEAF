#!/usr/bin/env python3
"""批量提取一个目标 RFC 的全部 BCP14 Anchor，并保存 S2 JSON。"""

from __future__ import annotations

import argparse
from dataclasses import asdict
import json
from pathlib import Path
import sys
from typing import Sequence


# 项目源码目录包含连字符，因此命令行脚本显式加入共享与阶段模块目录。
_PROJECT_ROOT = Path(__file__).resolve().parents[1]
_SHARED_SRC_DIR = _PROJECT_ROOT / "src"
_EXTRACT_AGENT_DIR = _PROJECT_ROOT / "src" / "extract-agent"
_PREPROCESSOR_DIR = _PROJECT_ROOT / "src" / "rfc-preprocessor"
for source_dir in (_SHARED_SRC_DIR, _EXTRACT_AGENT_DIR, _PREPROCESSOR_DIR):
    if str(source_dir) not in sys.path:
        sys.path.insert(0, str(source_dir))


from candidate_selection import select_bcp14_candidates  # noqa: E402
from extraction_agent import (  # noqa: E402
    ExtractionAgent,
    ExtractionAgentError,
    ExtractionResult,
)
from graph_loader import load_graph_json  # noqa: E402
from llm_backend import LLMBackendError, load_llm_backend  # noqa: E402
from retrieval_tools import GraphRetriever  # noqa: E402


JsonObject = dict[str, object]


def run_document_extraction(
    graph_json_path: Path,
    output_path: Path,
    config_path: Path,
    *,
    document_id: str,
    provider: str | None,
    max_rounds: int,
    overwrite: bool,
) -> JsonObject:
    """依次运行目标 Document 的 Anchor，并持续写入批次检查点。"""

    # 所有本地路径在首次模型调用前检查，避免昂贵任务运行到一半才失败。
    if not graph_json_path.is_file():
        raise ValueError(f"graph JSON does not exist: {graph_json_path}")
    if not config_path.is_file():
        raise ValueError(f"LLM config does not exist: {config_path}")
    if not output_path.parent.is_dir():
        raise ValueError(
            f"output directory does not exist: {output_path.parent}"
        )
    if output_path.exists() and not overwrite:
        raise ValueError(
            f"output already exists; use --overwrite to replace it: {output_path}"
        )

    # Candidate selection 只遍历目标 RFC；图中的外部 RFC 仍可被工具读取。
    graph = load_graph_json(graph_json_path)
    candidates = select_bcp14_candidates(graph, document_id=document_id)
    if not candidates:
        raise ValueError(f"no BCP14 candidates found for document: {document_id}")

    # 同一批次复用 backend、图和 prompt，但 Agent 为每个 Anchor 重建对话状态。
    backend = load_llm_backend(config_path, provider=provider)
    agent = ExtractionAgent(
        backend=backend,
        retriever=GraphRetriever(graph),
        max_rounds=max_rounds,
    )
    payload = _initial_batch_payload(
        graph_json_path=graph_json_path,
        document_id=document_id,
        provider=provider,
        candidate_count=len(candidates),
    )
    _write_checkpoint(output_path, payload)

    # 每个 Anchor 是独立任务；已知的单任务错误被记录后不终止整个批次。
    for index, anchor in enumerate(candidates, start=1):
        print(
            f"[{index}/{len(candidates)}] extracting {anchor.id}",
            file=sys.stderr,
        )
        try:
            result = agent.extract(anchor)
        except (ExtractionAgentError, LLMBackendError) as error:
            failed_anchors = payload["failed_anchors"]
            assert isinstance(failed_anchors, list)
            failed_anchors.append(
                {
                    "anchor_id": anchor.id,
                    "error_type": type(error).__name__,
                    "message": str(error),
                }
            )
            print(f"  failed: {error}", file=sys.stderr)
        else:
            _record_success(payload, anchor.id, result)
            print(
                "  completed: "
                f"units={len(result.semantic_units)} "
                f"rounds={result.rounds} "
                f"tool_calls={result.tool_call_count}",
                file=sys.stderr,
            )

        # 每完成一个 Anchor 就更新统计与文件，中断时保留此前的完整结果。
        _refresh_statistics(payload)
        _write_checkpoint(output_path, payload)

    # completed 表示所有候选均已尝试；失败详情仍由 failed_anchors 保存。
    payload["status"] = "completed"
    _refresh_statistics(payload)
    _write_checkpoint(output_path, payload)
    return payload


def _initial_batch_payload(
    *,
    graph_json_path: Path,
    document_id: str,
    provider: str | None,
    candidate_count: int,
) -> JsonObject:
    """创建不含任何模型结果的 S2 批次输出骨架。"""

    return {
        "schema_version": 1,
        "stage": "S2",
        "status": "running",
        "document_id": document_id,
        "source_graph": str(graph_json_path),
        "provider": provider,
        "semantic_units": [],
        "anchor_runs": [],
        "failed_anchors": [],
        "statistics": {
            "candidate_anchor_count": candidate_count,
            "processed_anchor_count": 0,
            "successful_anchor_count": 0,
            "failed_anchor_count": 0,
            "semantic_unit_count": 0,
            "anchors_with_retrieval": 0,
            "tool_call_count": 0,
            "retrieved_context_id_count": 0,
            "used_context_id_count": 0,
        },
    }


def _record_success(
    payload: JsonObject,
    anchor_id: str,
    result: ExtractionResult,
) -> None:
    """把一个成功任务的 SemanticUnit 和运行信息加入批次结果。"""

    # asdict 递归保留 Condition/Action 结构，并把程序生成的 provenance 写出。
    semantic_units = payload["semantic_units"]
    assert isinstance(semantic_units, list)
    semantic_units.extend(asdict(unit) for unit in result.semantic_units)

    # 逐 Anchor 记录用于分析检索率，不复制完整的原始 LLM JSON。
    used_context_ids = sorted(
        {
            context_id
            for unit in result.semantic_units
            for context_id in unit.provenance.used_context_ids
        }
    )
    anchor_runs = payload["anchor_runs"]
    assert isinstance(anchor_runs, list)
    anchor_runs.append(
        {
            "anchor_id": anchor_id,
            "model": result.model,
            "rounds": result.rounds,
            "tool_call_count": result.tool_call_count,
            "retrieved_context_ids": list(result.retrieved_context_ids),
            "used_context_ids": used_context_ids,
            "semantic_unit_ids": [
                unit.semantic_unit_id for unit in result.semantic_units
            ],
        }
    )


def _refresh_statistics(payload: JsonObject) -> None:
    """从现有结果重新计算统计，避免增量计数在异常后失真。"""

    anchor_runs = payload["anchor_runs"]
    failed_anchors = payload["failed_anchors"]
    semantic_units = payload["semantic_units"]
    assert isinstance(anchor_runs, list)
    assert isinstance(failed_anchors, list)
    assert isinstance(semantic_units, list)

    # 统计完全由已保存记录推导，因此每次检查点都能独立解释。
    payload["statistics"] = {
        "candidate_anchor_count": payload["statistics"][
            "candidate_anchor_count"
        ],
        "processed_anchor_count": len(anchor_runs) + len(failed_anchors),
        "successful_anchor_count": len(anchor_runs),
        "failed_anchor_count": len(failed_anchors),
        "semantic_unit_count": len(semantic_units),
        "anchors_with_retrieval": sum(
            run["tool_call_count"] > 0 for run in anchor_runs
        ),
        "tool_call_count": sum(
            run["tool_call_count"] for run in anchor_runs
        ),
        "retrieved_context_id_count": sum(
            len(run["retrieved_context_ids"]) for run in anchor_runs
        ),
        "used_context_id_count": sum(
            len(run["used_context_ids"]) for run in anchor_runs
        ),
    }


def _write_checkpoint(output_path: Path, payload: JsonObject) -> None:
    """通过同目录临时文件原子替换当前批次 JSON。"""

    # replace 避免进程恰好在写文件时中断而留下半个 JSON 文档。
    temporary_path = output_path.with_name(f".{output_path.name}.tmp")
    temporary_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary_path.replace(output_path)


def _build_argument_parser() -> argparse.ArgumentParser:
    """定义 RFC 全量语义提取的命令行参数。"""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "graph_json",
        type=Path,
        help="rfc-preprocessor 生成的 DocumentGraph JSON",
    )
    parser.add_argument(
        "output_json",
        type=Path,
        help="持续保存的 S2 JSON 输出路径",
    )
    parser.add_argument(
        "--config",
        required=True,
        type=Path,
        help="LLM backend TOML 配置路径",
    )
    parser.add_argument(
        "--document-id",
        default="RFC9250",
        help="只遍历该 Document 的 Anchor（默认：RFC9250）",
    )
    parser.add_argument(
        "--provider",
        help="覆盖 TOML 顶层 provider；省略时使用配置默认值",
    )
    parser.add_argument(
        "--max-rounds",
        type=int,
        default=8,
        help="每个 Anchor 的最大模型响应轮数（默认：8）",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="允许替换已经存在的输出文件",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """解析参数，执行批次，并依据失败任务数量返回退出状态。"""

    args = _build_argument_parser().parse_args(argv)
    if args.max_rounds < 1:
        print("error: max rounds must be at least 1", file=sys.stderr)
        return 1

    # 批次初始化错误在统一入口转换为简洁的非零退出信息。
    try:
        payload = run_document_extraction(
            args.graph_json.resolve(),
            args.output_json.resolve(),
            args.config.resolve(),
            document_id=args.document_id,
            provider=args.provider,
            max_rounds=args.max_rounds,
            overwrite=args.overwrite,
        )
    except (OSError, ValueError, LLMBackendError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1

    statistics = payload["statistics"]
    print(
        "batch completed: "
        f"processed={statistics['processed_anchor_count']} "
        f"successful={statistics['successful_anchor_count']} "
        f"failed={statistics['failed_anchor_count']} "
        f"semantic_units={statistics['semantic_unit_count']} "
        f"output={args.output_json.resolve()}",
        file=sys.stderr,
    )
    return 1 if statistics["failed_anchor_count"] else 0


# 导入脚本不会启动批量模型请求，只有直接执行时才进入命令行流程。
if __name__ == "__main__":
    raise SystemExit(main())
