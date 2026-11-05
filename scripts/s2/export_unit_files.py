#!/usr/bin/env python3
"""将结构化 S2 结果按 unit 拆分为阅读副本；不调用模型、不改写来源或语义。"""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re


def split_result(source: Path, destination: Path, graph_path: Path | None = None):
    """每个文件保留一个当前 unit；索引区分候选状态与原始交付资格。

    复核意见针对整次候选，路径不重写。original_unit_index 保留该 unit 在
    原候选列表中的位置。历史候选整体保存，因为不同修正轮次可能重新拆分
    unit，不能仅凭相同 U 编号假定历史对象一一对应。
    """
    if destination.exists():
        raise ValueError("output directory already exists; choose a new directory")
    raw = source.read_bytes()
    payload = json.loads(raw)
    if (payload.get("stage") != "S2" or payload.get("schema_version") != 2
            or payload.get("representation") != "structured_requirement_reviewed"):
        raise ValueError("expected reviewed structured S2 output")
    graph_path = graph_path or Path(payload["source_graph"])
    graph_raw = graph_path.read_bytes()
    if hashlib.sha256(graph_raw).hexdigest() != payload["source_graph_sha256"]:
        raise ValueError("source graph hash mismatch")
    blocks = {b["id"]: b["text"] for b in json.loads(graph_raw)["blocks"]}
    origin = {"path": str(source.resolve()), "sha256": hashlib.sha256(raw).hexdigest()}
    exported = {u["semantic_unit_id"]: u for u in payload["semantic_units"]}
    files, entries, missing, seen = {}, [], [], set()

    for record in payload["anchor_runs"]:
        key = (record["anchor_id"], record["repeat"])
        if key in seen:
            raise ValueError("duplicate anchor/repeat")
        seen.add(key)
        attempts = record.get("attempts", [])
        current = attempts[-1] if attempts else {}
        units = current.get("extraction", {}).get("semantic_units", [])
        if not units:
            # 中断时可能还没有当前候选。显式登记，不将上一轮结果冒充当前版本。
            missing.append({"anchor_id": key[0], "repeat": key[1], "status": record["status"]})
            continue

        # 收录当前及历史候选/复核实际引用的上下文；完整工具轨迹仍在原文件中。
        cited = set()
        for attempt in attempts:
            for unit in attempt.get("extraction", {}).get("semantic_units", []):
                cited.update(e["source_id"] for e in unit["evidence"])
            for issue in (attempt.get("review") or {}).get("issues", []):
                cited.update(e["source_id"] for e in issue["evidence"])
        history = [
            {"index": a["index"], "semantic_units": a.get("extraction", {}).get("semantic_units", []),
             "review": a.get("review")}
            for a in attempts[:-1]
        ]
        for index, unit in enumerate(units):
            unit_id = unit["semantic_unit_id"]
            if unit["provenance"]["anchor_id"] != key[0]:
                raise ValueError("unit belongs to a different anchor")
            filename = re.sub(r"[^A-Za-z0-9_.-]", "_", unit_id)
            if payload["repeat"] > 1:
                filename += f"_R{key[1]}"
            filename += ".json"
            if filename in files:
                raise ValueError("duplicate or colliding unit filenames")
            block_id = unit["provenance"]["source_block_id"]
            # 接受状态不一定等于原文件中的最终导出版本，例如存在多次重复运行。
            is_exported = (record["status"] == "accepted"
                           and record["repeat"] == payload["repeat"]
                           and exported.get(unit_id) == unit)
            files[filename] = {
                "source_s2": origin, "status": record["status"], "exported": is_exported,
                "repeat": key[1], "original_unit_index": index,
                "source_block": {"id": block_id, "text": blocks[block_id]},
                "semantic_units": [unit], "review": current.get("review"),
                "previous_attempts": history,
                "cited_context_blocks": [
                    {"id": bid, "text": blocks[bid]} for bid in sorted(cited - {block_id})
                ],
            }
            entries.append({"semantic_unit_id": unit_id, "repeat": key[1],
                            "status": record["status"], "exported": is_exported, "file": filename})

    manifest = {
        "source_s2": origin, "source_status": payload["status"],
        "purpose": "Per-unit reading copies, not a replacement for the version-pinned S3 input.",
        "statistics": {"unit_files": len(entries),
                       "status_counts": dict(Counter(e["status"] for e in entries)),
                       "exported_units": sum(e["exported"] for e in entries),
                       "runs_without_current_units": len(missing)},
        "units": entries, "runs_without_current_units": missing,
    }
    # 所有来源、命名及引用检查完成后才创建新目录；既有目录一律不覆盖。
    # 中途 I/O 失败时保留已写文件，调用方应换目录重试，不自动删除任何内容。
    destination.mkdir(parents=True, exist_ok=False)
    for name, data in {**files, "index.json": manifest}.items():
        with (destination / name).open("x", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
    return manifest


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="结构化 S2 总结果 JSON")
    parser.add_argument("--output-dir", type=Path, required=True, help="必须是尚不存在的新目录")
    parser.add_argument("--graph", type=Path, help="可选的文档图路径，内容哈希必须与原结果一致")
    args = parser.parse_args(argv)
    try:
        result = split_result(args.source, args.output_dir, args.graph)
    except (ValueError, KeyError, TypeError, OSError) as error:
        print(f"拆分失败：{type(error).__name__}；请检查输入结构、文档图和输出目录。")
        return 1
    print(json.dumps({"output_dir": str(args.output_dir), **result["statistics"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
