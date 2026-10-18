#!/usr/bin/env python3
"""独立运行 S2-v2 要求树实验；支持指定 anchor 或明确选择全量。"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile


_ROOT = Path(__file__).resolve().parents[1]
for directory in (_ROOT / "src", _ROOT / "src/extract-agent", _ROOT / "src/rfc-preprocessor", _ROOT / "src/s2-v2"):
    sys.path.insert(0, str(directory))

from candidate_selection import select_bcp14_candidates  # noqa: E402
from extraction_agent import ExtractionAgentError  # noqa: E402
from graph_loader import load_graph_json  # noqa: E402
from llm_backend import LLMBackendError, load_llm_backend  # noqa: E402
from requirement_agent import RequirementAgent  # noqa: E402
from requirement_output import REQUIREMENT_SCHEMA  # noqa: E402
from retrieval_tools import GraphRetriever  # noqa: E402


def _checkpoint(path: Path, payload: dict) -> None:
    """只替换本次运行已独占创建的文件；同目录临时文件保证原子落盘。"""
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=f".{path.name}.", suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(payload, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        # 只清理本函数创建的临时文件，不操作其他运行的结果或检查点。
        if temporary is not None and temporary.exists():
            temporary.unlink()


def _statistics(payload: dict) -> dict:
    runs = payload["anchor_runs"]
    return {
        "candidate_anchor_count": len(payload["requested_anchor_ids"]),
        "processed_anchor_count": len(runs),
        "successful_anchor_count": sum(run["status"] == "success" for run in runs),
        "failed_anchor_count": sum(run["status"] == "failed" for run in runs),
        "interrupted_anchor_count": sum(run["status"] == "interrupted" for run in runs),
        "semantic_unit_count": len(payload["semantic_units"]),
        # 包含失败任务已收到的工具请求，不与旧版仅统计成功任务的数值混为一谈。
        "requested_tool_call_count": sum(len(entry.get("tool_calls", []))
                                         for run in runs for entry in run["trace"]),
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("graph_json", type=Path)
    parser.add_argument("--document-id", required=True)
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--anchor-id", action="append", help="可重复指定；选择保持图中的顺序")
    selection.add_argument("--all", action="store_true", help="显式运行此文档全部候选 anchor")
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--provider")
    parser.add_argument("--max-rounds", type=int, default=8)
    parser.add_argument("--output", type=Path, required=True, help="新文件，不支持覆盖已有结果")
    args = parser.parse_args(argv)

    try:
        graph = load_graph_json(args.graph_json)
        candidates = select_bcp14_candidates(graph, document_id=args.document_id)
        if args.anchor_id:
            if len(args.anchor_id) != len(set(args.anchor_id)):
                raise ValueError("duplicate --anchor-id")
            missing = set(args.anchor_id) - {anchor.id for anchor in candidates}
            if missing:
                raise ValueError(f"unknown or ineligible anchor IDs: {sorted(missing)}")
            candidates = [anchor for anchor in candidates if anchor.id in args.anchor_id]
        if not candidates:
            raise ValueError("no candidate anchors selected")
        if args.max_rounds < 1:
            raise ValueError("max_rounds must be at least 1")
        if args.output.exists():
            raise ValueError("output already exists; choose a new path")
        backend = load_llm_backend(args.config, provider=args.provider)
        agent = RequirementAgent(backend=backend, retriever=GraphRetriever(graph), max_rounds=args.max_rounds)
        payload = {
            "schema_version": 2, "stage": "S2", "representation": "requirement_tree",
            "status": "running", "document_id": args.document_id,
            "source_graph": str(args.graph_json.resolve()),
            "source_graph_sha256": hashlib.sha256(args.graph_json.read_bytes()).hexdigest(),
            "prompt_sha256": agent.prompt_sha256,
            "schema_sha256": hashlib.sha256(json.dumps(REQUIREMENT_SCHEMA, sort_keys=True).encode()).hexdigest(),
            "max_rounds": args.max_rounds, "provider_override": args.provider,
            "requested_model": getattr(backend, "model", None),
            "requested_anchor_ids": [anchor.id for anchor in candidates],
            "semantic_units": [], "anchor_runs": [], "failed_anchors": [],
        }
        args.output.parent.mkdir(parents=True, exist_ok=True)
        # 原子排他创建在首次网络请求前完成，避免覆盖旧实验，也避免浪费模型调用。
        with args.output.open("x", encoding="utf-8"):
            pass
        payload["statistics"] = _statistics(payload)
        _checkpoint(args.output, payload)
    except (ValueError, OSError, KeyError, TypeError) as error:
        print(f"S2-v2 启动失败：{error}", file=sys.stderr)
        return 1

    code = 0
    try:
        for index, anchor in enumerate(candidates, 1):
            print(f"[{index}/{len(candidates)}] S2-v2 {anchor.id}", file=sys.stderr)
            run = {"anchor_id": anchor.id, "status": "running", "trace": []}
            payload["anchor_runs"].append(run)
            try:
                result = agent.extract(anchor, trace=run["trace"])
            except (ExtractionAgentError, LLMBackendError, ValueError, OSError, RecursionError) as error:
                run.update(status="failed", error_type=type(error).__name__)
                # 不记录可能包含 endpoint/远端内容的 backend 异常详情。
                if isinstance(error, (ValueError, ExtractionAgentError)):
                    run["validation_error"] = str(error)
                payload["failed_anchors"].append({"anchor_id": anchor.id, "error_type": type(error).__name__})
                print(f"  failed: {type(error).__name__}", file=sys.stderr)
            else:
                units = result.pop("semantic_units")
                run.update(result, status="success",
                           semantic_unit_ids=[unit["semantic_unit_id"] for unit in units],
                           used_context_ids=sorted({cid for unit in units for cid in unit["provenance"]["used_context_ids"]}))
                payload["semantic_units"].extend(units)
                print(f"  success: units={len(units)} rounds={run['rounds']} tools={run['tool_call_count']}", file=sys.stderr)
            payload["statistics"] = _statistics(payload)
            _checkpoint(args.output, payload)
        successes = payload["statistics"]["successful_anchor_count"]
        payload["status"] = "completed" if successes == len(candidates) else ("partial" if successes else "failed")
        code = 0 if payload["status"] == "completed" else 1
    except KeyboardInterrupt:
        payload["status"] = "interrupted"
        if payload["anchor_runs"] and payload["anchor_runs"][-1]["status"] == "running":
            payload["anchor_runs"][-1]["status"] = "interrupted"
        code = 130
    except OSError:
        # 磁盘故障不继续产生新的付费请求；上一个成功检查点仍保留。
        payload["status"] = "failed"
        print("S2-v2 检查点写入失败，已停止后续请求。", file=sys.stderr)
        code = 1
    finally:
        payload["statistics"] = _statistics(payload)
        try:
            _checkpoint(args.output, payload)
        except OSError:
            print("最终状态无法落盘，请检查上一个检查点。", file=sys.stderr)
            code = 1
    print(f"S2-v2 {payload['status']}：{args.output}", file=sys.stderr)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
