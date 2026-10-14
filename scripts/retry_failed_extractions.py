#!/usr/bin/env python3
"""重试 S2 批次中的失败 Anchor，并把结果写入新的批次 JSON。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import TYPE_CHECKING, Sequence


# 源码目录包含连字符；scripts 目录本身由 Python 自动加入导入路径。
_PROJECT_ROOT = Path(__file__).resolve().parents[1]
_SHARED_SRC_DIR = _PROJECT_ROOT / "src"
_EXTRACT_AGENT_DIR = _PROJECT_ROOT / "src" / "extract-agent"
_PREPROCESSOR_DIR = _PROJECT_ROOT / "src" / "rfc-preprocessor"
for source_dir in (_SHARED_SRC_DIR, _EXTRACT_AGENT_DIR, _PREPROCESSOR_DIR):
    if str(source_dir) not in sys.path:
        sys.path.insert(0, str(source_dir))


from extraction_agent import ExtractionAgent, ExtractionAgentError  # noqa: E402
from graph_loader import load_graph_json  # noqa: E402
from llm_backend import LLMBackendError, load_llm_backend  # noqa: E402
from retrieval_tools import GraphRetriever  # noqa: E402
from run_extraction_batch import (  # noqa: E402
    _record_success,
    _refresh_statistics,
    _write_checkpoint,
)


if TYPE_CHECKING:
    # 图类型只用于静态检查，运行时实例由 graph_loader 创建。
    from data_models import DocumentGraph


JsonObject = dict[str, object]


def retry_failed_extractions(
    graph_json_path: Path,
    input_batch_path: Path,
    output_batch_path: Path,
    config_path: Path,
    *,
    provider: str | None,
    max_rounds: int,
) -> JsonObject:
    """只重试输入批次中的失败 Anchor，并产生一份新的完整批次。"""

    # 输入与输出必须是不同文件，确保原始实验结果永远保持不变。
    if not graph_json_path.is_file():
        raise ValueError(f"graph JSON does not exist: {graph_json_path}")
    if not input_batch_path.is_file():
        raise ValueError(f"input S2 JSON does not exist: {input_batch_path}")
    if not config_path.is_file():
        raise ValueError(f"LLM config does not exist: {config_path}")
    if input_batch_path == output_batch_path:
        raise ValueError("input and output S2 JSON paths must be different")
    if output_batch_path.exists():
        raise ValueError(f"output already exists: {output_batch_path}")
    if not output_batch_path.parent.is_dir():
        raise ValueError(
            f"output directory does not exist: {output_batch_path.parent}"
        )

    # json.loads 创建独立对象；对 payload 的修改不会触碰输入文件。
    payload = _load_batch_payload(input_batch_path)
    failed_anchors = payload["failed_anchors"]
    assert isinstance(failed_anchors, list)
    if not failed_anchors:
        raise ValueError("input S2 batch has no failed anchors to retry")

    # 图仍是唯一的 Anchor 与 Block 来源，不信任批次文件自行提供任务内容。
    graph = load_graph_json(graph_json_path)
    document_id = payload["document_id"]
    assert isinstance(document_id, str)
    _validate_failed_anchors(
        failed_anchors,
        graph=graph,
        document_id=document_id,
        successful_runs=payload["anchor_runs"],
    )

    # Backend 配置先完成加载，避免配置错误留下没有执行价值的输出文件。
    backend = load_llm_backend(config_path, provider=provider)
    agent = ExtractionAgent(
        backend=backend,
        retriever=GraphRetriever(graph),
        max_rounds=max_rounds,
    )

    # 新文件先保存 retrying 检查点，随后每次尝试都原子更新。
    payload["retry_source"] = str(input_batch_path)
    payload["status"] = "retrying"
    _write_checkpoint(output_batch_path, payload)
    failures_to_retry = list(failed_anchors)

    # 仅遍历原始失败集合；本轮失败保留在同一位置，不会无限重试。
    for index, failure in enumerate(failures_to_retry, start=1):
        anchor_id = failure["anchor_id"]
        assert isinstance(anchor_id, str)
        anchor = graph.anchors[anchor_id]
        print(
            f"[{index}/{len(failures_to_retry)}] retrying {anchor_id}",
            file=sys.stderr,
        )

        try:
            result = agent.extract(anchor)
        except (ExtractionAgentError, LLMBackendError) as error:
            # 原始输入仍保存第一次错误；新文件记录本次最新失败原因。
            failure["error_type"] = type(error).__name__
            failure["message"] = str(error)
            failure["retry_attempted"] = True
            print(f"  failed again: {error}", file=sys.stderr)
        else:
            # 成功记录加入正式结果后，才移除对应失败项。
            _record_success(payload, anchor_id, result)
            failed_anchors.remove(failure)
            print(
                "  completed: "
                f"units={len(result.semantic_units)} "
                f"rounds={result.rounds} "
                f"tool_calls={result.tool_call_count}",
                file=sys.stderr,
            )

        _refresh_statistics(payload)
        _write_checkpoint(output_batch_path, payload)

    # completed 表示本轮所有失败项均已尝试，剩余失败数由统计明确给出。
    payload["status"] = "completed"
    _refresh_statistics(payload)
    _write_checkpoint(output_batch_path, payload)
    return payload


def _load_batch_payload(batch_path: Path) -> JsonObject:
    """加载并检查重试流程依赖的最小 S2 批次结构。"""

    payload = json.loads(batch_path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("S2 batch JSON root must be an object")
    if payload.get("schema_version") != 1 or payload.get("stage") != "S2":
        raise ValueError("retry requires an S2 batch with schema_version=1")
    if not isinstance(payload.get("document_id"), str):
        raise ValueError("S2 batch document_id must be a string")

    # 复用批次函数前，先保证其读取的四个集合都具有预期容器类型。
    for field in (
        "semantic_units",
        "anchor_runs",
        "failed_anchors",
    ):
        if not isinstance(payload.get(field), list):
            raise ValueError(f"S2 batch {field} must be a list")
    if not isinstance(payload.get("statistics"), dict):
        raise ValueError("S2 batch statistics must be an object")
    return payload


def _validate_failed_anchors(
    failed_anchors: list[object],
    *,
    graph: DocumentGraph,
    document_id: str,
    successful_runs: object,
) -> None:
    """确认失败 ID 唯一、存在于图中且不与成功记录重叠。"""

    if not isinstance(successful_runs, list):
        raise ValueError("S2 batch anchor_runs must be a list")

    # 成功 ID 用于防止损坏的批次文件重复加入同一个 Anchor 的结果。
    successful_ids: set[str] = set()
    for index, run in enumerate(successful_runs):
        if not isinstance(run, dict) or not isinstance(run.get("anchor_id"), str):
            raise ValueError(f"anchor_runs[{index}] has no valid anchor_id")
        successful_ids.add(run["anchor_id"])

    failed_ids: set[str] = set()
    for index, failure in enumerate(failed_anchors):
        if not isinstance(failure, dict):
            raise ValueError(f"failed_anchors[{index}] must be an object")
        anchor_id = failure.get("anchor_id")
        if not isinstance(anchor_id, str) or not anchor_id:
            raise ValueError(
                f"failed_anchors[{index}].anchor_id must be a non-empty string"
            )
        if anchor_id in failed_ids:
            raise ValueError(f"duplicate failed anchor ID: {anchor_id}")
        if anchor_id in successful_ids:
            raise ValueError(
                f"anchor appears as both successful and failed: {anchor_id}"
            )

        # DocumentGraph 的字典关系在 loader 中已校验，这里只限定目标 RFC。
        anchor = graph.anchors.get(anchor_id)
        if anchor is None:
            raise ValueError(f"failed anchor is not in graph: {anchor_id}")
        block = graph.blocks[anchor.block_id]
        if block.document_id != document_id:
            raise ValueError(
                f"failed anchor {anchor_id} is outside target {document_id}"
            )
        failed_ids.add(anchor_id)


def _build_argument_parser() -> argparse.ArgumentParser:
    """定义失败 Anchor 重试与合并脚本的参数。"""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "graph_json",
        type=Path,
        help="原批次使用的 DocumentGraph JSON",
    )
    parser.add_argument(
        "input_batch_json",
        type=Path,
        help="包含 failed_anchors 的原始 S2 JSON",
    )
    parser.add_argument(
        "output_batch_json",
        type=Path,
        help="重试结果写入的新 S2 JSON",
    )
    parser.add_argument(
        "--config",
        required=True,
        type=Path,
        help="LLM backend TOML 配置路径",
    )
    parser.add_argument(
        "--provider",
        help="覆盖 TOML 顶层 provider；省略时使用配置默认值",
    )
    parser.add_argument(
        "--max-rounds",
        type=int,
        default=8,
        help="每个失败 Anchor 的最大模型响应轮数（默认：8）",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """执行失败项重试，并以剩余失败数量决定退出状态。"""

    args = _build_argument_parser().parse_args(argv)
    if args.max_rounds < 1:
        print("error: max rounds must be at least 1", file=sys.stderr)
        return 1

    # 初始化、模型和输出错误统一在命令行边界转换为简洁错误信息。
    try:
        payload = retry_failed_extractions(
            args.graph_json.resolve(),
            args.input_batch_json.resolve(),
            args.output_batch_json.resolve(),
            args.config.resolve(),
            provider=args.provider,
            max_rounds=args.max_rounds,
        )
    except (
        OSError,
        json.JSONDecodeError,
        ValueError,
        LLMBackendError,
    ) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1

    statistics = payload["statistics"]
    assert isinstance(statistics, dict)
    print(
        "retry batch completed: "
        f"successful={statistics['successful_anchor_count']} "
        f"failed={statistics['failed_anchor_count']} "
        f"semantic_units={statistics['semantic_unit_count']} "
        f"output={args.output_batch_json.resolve()}",
        file=sys.stderr,
    )
    return 1 if statistics["failed_anchor_count"] else 0


# 导入脚本不会重试模型任务，只有直接执行时才运行命令行入口。
if __name__ == "__main__":
    raise SystemExit(main())
