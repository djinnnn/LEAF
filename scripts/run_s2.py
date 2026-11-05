#!/usr/bin/env python3
"""运行新结构的指定或全量 anchor 生成、复核和有界修正；只导出通过的结果。"""

import argparse
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import sys
import time
import tomllib
import traceback

ROOT = Path(__file__).resolve().parents[1]
for directory in ("src", "src/retrieval", "src/rfc-preprocessor", "src/requirement-extraction"):
    sys.path.insert(0, str(ROOT / directory))

from candidate_selection import select_bcp14_candidates
from graph_loader import load_graph_json
from llm_backend import LLMBackendError, load_llm_backend
from retrieval_tools import GraphRetriever
from checkpoint import _checkpoint
from structured_requirement import STRUCTURED_OUTPUT_SCHEMA
from structured_requirement_pipeline import StructuredRequirementPipeline
from review_statistics import pipeline_review_rows, ratio, summarize_reviews


def load_selected_env(path, key_name):
    """显式读取选定密钥的单行字面值，不 source 文件、不执行插值、不打印内容。"""
    pattern = re.compile(r"(?:export\s+)?" + re.escape(key_name) + r"\s*=\s*(.*)")
    selected = None
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        match = pattern.fullmatch(line.strip())
        if match:
            words = shlex.split(match.group(1), comments=True)
            if len(words) != 1 or not words[0] or "$" in words[0]:
                raise ValueError("unsupported selected credential syntax")
            selected = words[0]
    if selected is None:
        raise ValueError("selected credential is missing from env file")
    os.environ[key_name] = selected


class MeasuredBackend:
    """计数与耗时用于控制实验成本；不保存配置、请求头或远端错误正文。"""

    def __init__(self, backend, limit):
        self.backend, self.limit, self.metrics = backend, limit, []

    def generate(self, messages, *, tools=(), response_schema=None):
        if len(self.metrics) >= self.limit:
            raise LLMBackendError("experiment request budget exhausted", details={"category": "budget_exhausted"})
        metric = {"index": len(self.metrics) + 1, "status": "requesting", "finish_reason": None}
        self.metrics.append(metric)
        print(f"  request {metric['index']}", flush=True)
        started = time.monotonic()
        try:
            response = self.backend.generate(messages, tools=tools, response_schema=response_schema)
        except Exception:
            metric["status"] = "failed"
            raise
        finally:
            metric["elapsed_seconds"] = round(time.monotonic() - started, 3)
        metric.update(status="received", model=response.model, tool_calls=len(response.tool_calls),
                      finish_reason=response.metadata.get("finish_reason"))
        usage = response.metadata.get("usage")
        if isinstance(usage, dict):
            metric["usage"] = {key: value for key, value in usage.items()
                               if key in ("prompt_tokens", "completion_tokens", "total_tokens")
                               and type(value) is int}
        return response


def restore_checkpoint(previous, current):
    """核对续跑契约并恢复历史；输出另存，预算累计，不静默混合实验版本。"""
    for key in ("schema_version", "stage", "representation", "source_graph_sha256",
                "prompt_sha256", "review_prompt_sha256", "schema_sha256",
                "requested_model", "schema_mode", "requested_anchor_ids",
                "repeat", "max_rounds", "max_repairs"):
        if previous.get(key) != current[key]:
            raise ValueError(f"resume mismatch: {key}")
    # Missing fields on old checkpoints mean unspecified, not enabled/high.
    for key in ("thinking", "reasoning_effort"):
        if previous.get(key) != current.get(key):
            raise ValueError(f"resume mismatch: {key}")
    records = previous["anchor_runs"]
    expected = [(anchor, repetition) for repetition in range(1, current["repeat"] + 1)
                for anchor in current["requested_anchor_ids"]]
    if [(r["anchor_id"], r["repeat"]) for r in records] != expected[:len(records)]:
        raise ValueError("invalid checkpoint run order")
    for record in records:
        if record["status"] not in ("accepted", "unresolved", "needs_revision",
                                     "failed", "interrupted", "running"):
            raise ValueError("invalid checkpoint status")
        attempts = record.get("attempts", [])
        if (len(attempts) > current["max_repairs"] + 1
                or [a["index"] for a in attempts] != list(range(len(attempts)))):
            raise ValueError("invalid checkpoint attempts")
        for index, attempt in enumerate(attempts):
            if not isinstance(attempt["extraction_trace"], list) or not isinstance(attempt["review_trace"], list):
                raise ValueError("invalid checkpoint traces")
            if "review" in attempt and "extraction" not in attempt:
                raise ValueError("checkpoint review without extraction")
            if index < len(attempts) - 1 and attempt.get("review", {}).get("decision") != "revise":
                raise ValueError("invalid checkpoint repair history")
        if record["status"] in ("accepted", "unresolved", "needs_revision"):
            if not attempts or "review" not in attempts[-1]:
                raise ValueError("terminal checkpoint lacks review")
            last = attempts[-1]
            units, decision = last["extraction"]["semantic_units"], last["review"]["decision"]
            status = ("accepted" if units and not any(u["issues"] for u in units) else "unresolved") \
                if decision == "pass" else {"unresolved": "unresolved", "revise": "needs_revision"}[decision]
            if record["status"] != status:
                raise ValueError("checkpoint status differs from review")
    metrics = previous["request_metrics"]
    if [m["index"] for m in metrics] != list(range(1, len(metrics) + 1)):
        raise ValueError("invalid checkpoint request history")
    if len(metrics) >= current["max_requests"]:
        raise ValueError("resume request budget exhausted; increase --max-requests")
    current.update(anchor_runs=records, request_metrics=metrics, started_at=previous["started_at"])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("graph", type=Path)
    parser.add_argument("--document-id", default="RFC9250")
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--anchor-id", action="append", help="指定 anchor，可重复传入")
    selection.add_argument("--all", action="store_true", help="处理目标文档的全部 BCP14 候选 anchor")
    parser.add_argument("--config", type=Path, default=ROOT / "src/llm/llm.toml")
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--output", type=Path, required=True,
                        help="总结果 JSON；同时自动写入同名 .anchors/ 目录中的逐 anchor 结果")
    parser.add_argument("--resume", type=Path, help="读取旧检查点，从未完成阶段继续；必须另存新 output")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--max-rounds", type=int, default=12)
    parser.add_argument("--max-repairs", type=int, default=2)
    parser.add_argument("--max-requests", type=int, default=1000)
    args = parser.parse_args(argv)
    anchor_directory = args.output.with_suffix(".anchors")
    try:
        if args.repeat < 1 or args.max_requests < 1:
            raise ValueError("invalid experiment limits")
        if args.output.exists() or args.output.is_symlink():
            raise ValueError("output already exists")
        if anchor_directory.exists() or anchor_directory.is_symlink():
            raise ValueError("anchor output directory already exists")
        if args.anchor_id is not None and len(args.anchor_id) != len(set(args.anchor_id)):
            raise ValueError("duplicate anchor IDs")
        graph = load_graph_json(args.graph)
        eligible = {a.id: a for a in select_bcp14_candidates(graph, document_id=args.document_id)}
        # 全量与单项共用候选选择器，沿用其顺序和文档过滤规则，不扩大提取范围。
        # 空候选在加载凭证、创建后端和输出文件之前报错，避免误报全量成功。
        anchor_ids = list(eligible) if args.all else args.anchor_id
        anchors = [eligible[key] for key in anchor_ids]
        if not anchors:
            raise ValueError("no eligible anchors")
        if any(not key or key in {".", ".."} or any(c in key for c in ("/", "\\", "\0"))
               for key in anchor_ids):
            raise ValueError("anchor ID cannot be used as a filename")
        config = tomllib.loads(args.config.read_text(encoding="utf-8"))
        if args.env_file:
            load_selected_env(args.env_file, config["providers"][config["provider"]]["api_key_env"])
        raw_backend = load_llm_backend(args.config)
        backend = MeasuredBackend(raw_backend, args.max_requests)
        pipeline = StructuredRequirementPipeline(backend=backend, retriever=GraphRetriever(graph),
                                                max_rounds=args.max_rounds, max_repairs=args.max_repairs)
        payload = {
            "schema_version": 2, "stage": "S2", "representation": "structured_requirement_reviewed",
            "status": "running", "source_graph": str(args.graph.resolve()),
            "source_graph_sha256": hashlib.sha256(args.graph.read_bytes()).hexdigest(),
            "prompt_sha256": pipeline.extractor.prompt_sha256,
            "review_prompt_sha256": pipeline.reviewer.prompt_sha256,
            "schema_sha256": hashlib.sha256(json.dumps(STRUCTURED_OUTPUT_SCHEMA, sort_keys=True).encode()).hexdigest(),
            "requested_model": raw_backend.model, "schema_mode": raw_backend.schema_mode,
            "thinking": getattr(raw_backend, "thinking", None),
            "reasoning_effort": getattr(raw_backend, "reasoning_effort", None),
            "requested_anchor_ids": anchor_ids, "repeat": args.repeat,
            "max_rounds": args.max_rounds, "max_repairs": args.max_repairs, "max_requests": args.max_requests,
            "started_at": datetime.now(timezone.utc).isoformat(),
            "anchor_runs": [], "semantic_units": [], "request_metrics": backend.metrics,
        }
        if args.resume:
            restore_checkpoint(json.loads(args.resume.read_text(encoding="utf-8")), payload)
            backend.metrics = payload["request_metrics"]
            payload["resumed_from"] = str(args.resume.resolve())
            payload["resumed_at"] = datetime.now(timezone.utc).isoformat()
        args.output.parent.mkdir(parents=True, exist_ok=True)
        anchor_directory.mkdir(exist_ok=False)
        with args.output.open("x", encoding="utf-8"):
            pass
    except (ValueError, KeyError, OSError, TypeError):
        traceback.print_exc()
        return 1

    written_anchors = {}

    def save():
        # 各次运行均独立生成和复核。只有所有指定重复均接受才导出该 anchor 的
        # 最后一次候选，不混合不同版本的树，也不将候选/失败结果混入 semantic_units。
        payload["semantic_units"] = []
        exported_anchors = set()
        for anchor in anchors:
            runs = [r for r in payload["anchor_runs"] if r["anchor_id"] == anchor.id]
            if len(runs) == args.repeat and all(r["status"] == "accepted" for r in runs):
                payload["semantic_units"].extend(runs[-1]["attempts"][-1]["extraction"]["semantic_units"])
                exported_anchors.add(anchor.id)
        payload["statistics"] = {
            "requested_runs": len(anchors) * args.repeat,
            "processed_runs": len(payload["anchor_runs"]),
            "accepted_runs": sum(r["status"] == "accepted" for r in payload["anchor_runs"]),
            "semantic_unit_count": len(payload["semantic_units"]),
            "api_requests": len(backend.metrics),
        }
        # 每次阶段检查点都保存复核明细与统计；无参考标注时不输出伪“正确率”。
        payload["statistics"]["acceptance_rate_over_requested"] = ratio(
            payload["statistics"]["accepted_runs"], payload["statistics"]["requested_runs"])
        payload["review_rounds"] = pipeline_review_rows(payload["anchor_runs"])
        payload["review_statistics"] = summarize_reviews(payload["review_rounds"])
        _checkpoint(args.output, payload)
        # 每个 anchor 直接保存最后执行轮次的当前候选；历史仍在总检查点中。
        # 最新尝试尚无提取结果时保持空列表，不回退到上一轮候选。
        latest = {record["anchor_id"]: record for record in payload["anchor_runs"]}
        for anchor_id, record in latest.items():
            attempts = record.get("attempts", [])
            current = attempts[-1] if attempts else {}
            result = {"anchor_id": anchor_id, "repeat": record["repeat"],
                      "status": record["status"], "exported": anchor_id in exported_anchors,
                      "semantic_units": current.get("extraction", {}).get("semantic_units", [])}
            if written_anchors.get(anchor_id) != result:
                _checkpoint(anchor_directory / (anchor_id + ".json"), result)
                written_anchors[anchor_id] = deepcopy(result)

    try:
        save()
        for repetition in range(1, args.repeat + 1):
            for anchor in anchors:
                record = next((r for r in payload["anchor_runs"]
                               if r["anchor_id"] == anchor.id and r["repeat"] == repetition), None)
                # 已终结的语义判断不因续跑重新抽样；只继续故障/中断及尚未开始的任务。
                if record is not None and record["status"] in ("accepted", "unresolved", "needs_revision"):
                    print(f"[repeat {repetition}/{args.repeat}] {anchor.id} skipped ({record['status']})", flush=True)
                    continue
                print(f"[repeat {repetition}/{args.repeat}] {anchor.id}", flush=True)
                resume_record = record is not None
                if record is None:
                    record = {"anchor_id": anchor.id, "repeat": repetition, "status": "running"}
                    payload["anchor_runs"].append(record)
                try:
                    pipeline.run(anchor, record=record, checkpoint=save, resume=resume_record)
                except (ValueError, TypeError, RuntimeError, RecursionError) as error:
                    record.update(status="failed", error_type=type(error).__name__)
                    if isinstance(error, LLMBackendError):
                        record["backend_error"] = {key: value for key, value in error.details.items()
                                                   if key in ("category", "http_status", "cause_type")}
                        save()
                        raise  # 后端/预算故障停止，不能继续发起付费请求。
                    record["validation_error"] = str(error)
                print(" ", record["status"], flush=True)
                save()
        payload["status"] = "completed" if all(r["status"] == "accepted" for r in payload["anchor_runs"]) else "partial"
    except KeyboardInterrupt:
        payload["status"] = "interrupted"
    except (LLMBackendError, OSError):
        payload["status"] = "failed"
    finally:
        for record in payload["anchor_runs"]:
            if record["status"] == "running":
                record["status"] = "interrupted" if payload["status"] == "interrupted" else "failed"
        payload["finished_at"] = datetime.now(timezone.utc).isoformat()
        try:
            save()
        except OSError:
            print("最终检查点写入失败，已停止请求。", file=sys.stderr)
            return 1
    print(json.dumps({"status": payload["status"], "statistics": payload["statistics"],
                      "output": str(args.output), "anchor_output_dir": str(anchor_directory)},
                     ensure_ascii=False), flush=True)
    return 0 if payload["status"] == "completed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
