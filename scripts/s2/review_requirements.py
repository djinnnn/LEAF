#!/usr/bin/env python3
"""对固定版本候选独立复核并保存 JSON/CSV；不重新提取，不修改原 S2 结果。"""

import argparse
import csv
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import time
import tomllib

# 从新位置加载对应阶段的脚本。
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

from run_s2 import (ROOT, MeasuredBackend, load_selected_env, load_graph_json,
                               load_llm_backend, GraphRetriever, LLMBackendError, _checkpoint)
from review_statistics import candidate_sha256, summarize_reviews
from structured_requirement import parse_structured_output
from structured_requirement_pipeline import StructuredRequirementReviewer


def file_hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_cases(source_path, cases_path):
    """调用 API 前锁定来源、候选版本和已有证据，不把参考答案传给复核器。"""
    source = json.loads(source_path.read_text(encoding="utf-8"))
    labels = json.loads(cases_path.read_text(encoding="utf-8"))
    if (source.get("representation") != "structured_requirement_reviewed"
            or labels["source_s2_sha256"] != file_hash(source_path)):
        raise ValueError("source result differs from reference cases")
    graph_path = Path(source["source_graph"])
    if file_hash(graph_path) != source["source_graph_sha256"]:
        raise ValueError("source graph hash mismatch")
    graph = load_graph_json(graph_path)
    selected, seen = [], set()
    for case in labels["cases"]:
        key = (case["anchor_id"], case.get("source_repeat", 1))
        if key in seen or case.get("expected_decision") not in (None, "pass", "revise", "unresolved"):
            raise ValueError("duplicate case or invalid reference decision")
        seen.add(key)
        matches = [r for r in source["anchor_runs"]
                   if (r["anchor_id"], r.get("repeat", 1)) == key]
        if len(matches) != 1:
            raise ValueError("case must identify exactly one source run")
        attempt = matches[0]["attempts"][-1]
        extraction = attempt["extraction"]
        units = extraction["semantic_units"]
        if candidate_sha256(units) != case["candidate_sha256"]:
            raise ValueError("candidate hash differs from reference case")
        anchor = graph.anchors[case["anchor_id"]]
        # 仅重用原提取已记录的正文；不把整张图、旧复核意见或参考标注预先喂给模型。
        context_ids = sorted(set(extraction.get("retrieved_context_ids", []))
                             | set(extraction.get("reused_context_ids", [])))
        sources = {i: graph.blocks[i].text for i in {anchor.block_id, *context_ids}}
        parse_structured_output(json.dumps({"semantic_units": [
            {k: u[k] for k in ("requirement", "evidence", "issues")} for u in units]}), sources=sources)
        context_trace = [{"tool_results": [{"result": {"id": i, "text": sources[i]}}
                                           for i in context_ids]}]
        selected.append((case, anchor, units, context_trace, attempt.get("review")))
    if not selected:
        raise ValueError("empty case selection")
    return source, labels, graph, selected


def flatten(value, prefix=""):
    """将嵌套指标展开为固定含义列名；空值在 CSV 中留空，JSON 中为 null。"""
    result = {}
    for key, item in value.items():
        name = f"{prefix}.{key}" if prefix else key
        if isinstance(item, dict):
            result.update(flatten(item, name))
        else:
            result[name] = item
    return result


def save_report(directory, payload):
    """JSON 是权威记录；两个 CSV 是同一检查点的统计及逐条判断阅读副本。"""
    payload["statistics"] = summarize_reviews(payload["reviews"])
    _checkpoint(directory / "results.json", payload)
    summary = {key: payload.get(key) for key in (
        "mode", "status", "started_at", "finished_at", "source_s2_sha256", "cases_sha256",
        "review_prompt_sha256", "requested_model", "schema_mode", "annotation_origin")}
    summary.update(flatten(payload["statistics"]))
    summary["api_requests"] = len(payload["request_metrics"])
    rows = [{k: r.get(k) for k in (
        "anchor_id", "source_repeat", "repeat", "candidate_sha256", "status", "decision",
        "reference_decision", "eligible", "api_requests", "elapsed_seconds", "error_type")}
            for r in payload["reviews"]]
    for name, data in (("summary.csv", [summary]), ("reviews.csv", rows)):
        # 只写本次独占创建的目录；临时文件替换避免读到半个 CSV。
        temporary = directory / (name + ".tmp")
        with temporary.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(data[0]))
            writer.writeheader()
            writer.writerows(data)
        temporary.replace(directory / name)


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("source", type=Path)
    cli.add_argument("--cases", type=Path, required=True)
    cli.add_argument("--output-dir", type=Path, required=True)
    cli.add_argument("--recorded", action="store_true", help="统计原有判断，不调用模型")
    cli.add_argument("--repeat", type=int, default=1)
    cli.add_argument("--config", type=Path, default=ROOT / "src/llm/llm.toml")
    cli.add_argument("--env-file", type=Path)
    cli.add_argument("--max-rounds", type=int, default=12)
    cli.add_argument("--max-requests", type=int, default=56)
    args = cli.parse_args(argv)
    if args.output_dir.exists() or min(args.repeat, args.max_rounds, args.max_requests) < 1:
        raise ValueError("choose a new output directory and positive limits")
    if args.recorded and args.repeat != 1:
        raise ValueError("recorded judgments cannot be duplicated as independent repeats")
    source, labels, graph, selected = load_cases(args.source, args.cases)
    if args.recorded and any(item[4] is None for item in selected):
        raise ValueError("a selected candidate has no recorded review")
    backend = reviewer = None
    if not args.recorded:
        config = tomllib.loads(args.config.read_text(encoding="utf-8"))
        if args.env_file:
            load_selected_env(args.env_file, config["providers"][config["provider"]]["api_key_env"])
        raw = load_llm_backend(args.config)
        backend = MeasuredBackend(raw, args.max_requests)
        reviewer = StructuredRequirementReviewer(backend=backend, retriever=GraphRetriever(graph),
                                                  max_rounds=args.max_rounds)
    payload = {
        "schema_version": 1, "stage": "S2_review_experiment", "status": "running",
        "mode": "recorded" if args.recorded else "live",
        "source_s2": str(args.source.resolve()), "source_s2_sha256": file_hash(args.source),
        "source_graph_sha256": source["source_graph_sha256"],
        "cases_path": str(args.cases.resolve()), "cases_sha256": file_hash(args.cases),
        "annotation_origin": labels["annotation_origin"],
        "evaluation_note": "参考标注一致性，不是独立人工金标准正确率；判断一致不保证理由正确。",
        "requested_model": source["requested_model"] if args.recorded else raw.model,
        "schema_mode": source["schema_mode"] if args.recorded else raw.schema_mode,
        "review_prompt_sha256": source["review_prompt_sha256"] if args.recorded else reviewer.prompt_sha256,
        "started_at": datetime.now(timezone.utc).isoformat(), "finished_at": None,
        "max_rounds": args.max_rounds, "max_requests": args.max_requests,
        "request_metrics": [] if args.recorded else backend.metrics, "reviews": [],
    }
    for repetition in range(1, args.repeat + 1):
        for case, _, units, _, _ in selected:
            payload["reviews"].append({"anchor_id": case["anchor_id"],
                "source_repeat": case.get("source_repeat", 1), "repeat": repetition,
                "candidate_sha256": candidate_sha256(units), "status": "not_started",
                "decision": None, "reference_decision": case.get("expected_decision"),
                "eligible": False, "review_trace": []})
    args.output_dir.mkdir(parents=True, exist_ok=False)
    save_report(args.output_dir, payload)
    try:
        for index, row in enumerate(payload["reviews"]):
            _, anchor, units, context_trace, old_report = selected[index % len(selected)]
            row["status"] = "running"
            save_report(args.output_dir, payload)
            print(f"[{index + 1}/{len(payload['reviews'])}] {anchor.id}", flush=True)
            started, before = time.monotonic(), len(payload["request_metrics"])
            try:
                report = old_report if args.recorded else reviewer.review(
                    anchor, units, context_trace=context_trace, trace=row["review_trace"])
                row.update(status="reviewed", report=report, decision=report["decision"],
                           eligible=bool(report["decision"] == "pass" and units
                                         and not any(u["issues"] for u in units)))
            except (ValueError, TypeError, RuntimeError, RecursionError) as error:
                row.update(status="failed", error_type=type(error).__name__)
                if isinstance(error, LLMBackendError):
                    row["backend_error"] = {k: v for k, v in error.details.items()
                                            if k in ("category", "http_status", "cause_type")}
                    raise  # 后端故障/预算耗尽停止，不把运行失败算成语义拒绝。
                row["validation_error"] = str(error)
            except KeyboardInterrupt:
                row["status"] = "interrupted"
                raise
            finally:
                row.update(elapsed_seconds=round(time.monotonic() - started, 3),
                           api_requests=len(payload["request_metrics"]) - before)
                save_report(args.output_dir, payload)
        payload["status"] = "completed" if all(r["status"] == "reviewed"
                                              for r in payload["reviews"]) else "partial"
    except KeyboardInterrupt:
        payload["status"] = "interrupted"
    except (LLMBackendError, OSError):
        payload["status"] = "failed"
    finally:
        payload["finished_at"] = datetime.now(timezone.utc).isoformat()
        for row in payload["reviews"]:
            if row["status"] == "running":
                row["status"] = "interrupted" if payload["status"] == "interrupted" else "failed"
        save_report(args.output_dir, payload)
    print(json.dumps({"status": payload["status"], "statistics": payload["statistics"],
                      "output_dir": str(args.output_dir)}, ensure_ascii=False))
    return 0 if payload["status"] == "completed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
