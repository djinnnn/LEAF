#!/usr/bin/env python3
"""Extract complete semantic units from an S2 section result into readable files."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys


FIELD_DESCRIPTIONS = {
    "stage": "阶段标记；此脚本处理 S2。",
    "variant": "输出版本；此脚本处理 section 版本。",
    "document_id": "来源文档标识。",
    "input_sha256": "输入快照的校验信息。",
    "runs": "按小节保存的运行结果。",
    "target": "本节元数据、原文 blocks 和规范词 anchors。",
    "status": "本节运行状态。",
    "delivered": "是否正式交付；不等同于人工确认语义正确。",
    "candidate": "正式交付的完整候选；包含 semantic_units。",
    "versions": "历史候选及复核报告；未交付时仅提取最后一版候选。",
    "context_package": "取证后累计取得的上下文材料。",
    "reason": "停止或失败原因（如果存在）。",
    "repair_count": "修订次数。",
    "retrievals": "上下文检索记录。",
    "sessions": "模型会话记录，阅读语义单元时可跳过。",
    "steps": "调用步骤记录，阅读语义单元时可跳过。",
    "usage_by_stage": "各阶段调用用量统计。",
    "requirement": "完整语义树：绑定、上下文、条件、规范、逻辑及行为表达。",
    "evidence": "支持语义树的原文引证及对应路径。",
    "issues": "该候选已记录的未解决语义问题。",
}


def formatted(value):
    return json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n"


def anchor_ids(value):
    if isinstance(value, dict):
        if value.get("kind") == "op" and value.get("name") == "norm":
            yield value["anchor_id"]
        for child in value.values():
            yield from anchor_ids(child)
    elif isinstance(value, list):
        for child in value:
            yield from anchor_ids(child)


def cell(value):
    return str(value).replace("|", "\\|").replace("\n", " ")


def extract(source, destination):
    """Prepare all files, then write to a new directory without changing source data."""
    if destination.exists():
        raise ValueError(f"输出目录已存在，拒绝覆盖：{destination}")
    raw = source.read_bytes()
    data = json.loads(raw)
    if not isinstance(data, dict) or data.get("stage") != "S2" or data.get("variant") != "section":
        raise ValueError("输入必须是 stage=S2、variant=section 的 result.json")
    runs = data.get("runs")
    if not isinstance(runs, list):
        raise ValueError("runs 必须是数组")

    files, sections, unit_fields = {}, [], set()
    counts = {"sections": len(runs), "delivered_sections": 0,
              "not_delivered_sections": 0, "delivered_units": 0,
              "not_delivered_units": 0}
    for run_index, run in enumerate(runs):
        delivered = run.get("delivered") is True
        group = "delivered" if delivered else "not-delivered"
        versions = run.get("versions", [])
        latest = versions[-1] if versions else {}
        if delivered:
            candidate = run.get("candidate")
            if candidate is None:
                raise ValueError(f"runs[{run_index}] 标为已交付，但没有 candidate")
            candidate_path = f"/runs/{run_index}/candidate"
        else:
            candidate = latest.get("candidate")
            candidate_path = (f"/runs/{run_index}/versions/{len(versions) - 1}/candidate"
                              if candidate is not None else None)
        units = [] if candidate is None else candidate["semantic_units"]
        if not isinstance(units, list):
            raise ValueError(f"{candidate_path}/semantic_units 必须是数组")

        target = run["target"]
        section = target["section"]
        slug = re.sub(r"[^A-Za-z0-9._-]+", "-", str(section.get("number") or section["id"]))
        folder = f"{group}/{run_index + 1:02d}-{slug}"
        anchors = {anchor["id"]: anchor for anchor in target["anchors"]}
        entries = []
        for unit_index, unit in enumerate(units):
            if not isinstance(unit, dict) or not {"requirement", "evidence", "issues"} <= unit.keys():
                raise ValueError(f"{candidate_path}/semantic_units/{unit_index} 缺少语义单元字段")
            unit_fields.update(unit)
            name = f"unit-{unit_index + 1:03d}.json"
            path = f"{folder}/{name}"
            # Preserve every field and the entire tree; never flatten or split norms.
            files[path] = formatted(unit)
            references = list(dict.fromkeys(anchor_ids(unit["requirement"])))
            entries.append({
                "file": path,
                "source_pointer": f"{candidate_path}/semantic_units/{unit_index}",
                "anchors": [anchors[reference] for reference in references],
                "issue_count": len(unit["issues"]),
            })

        metadata = {
            "source_result": str(source.resolve()), "run_index": run_index,
            "status": run.get("status"), "delivered": delivered,
            "reason": run.get("reason"), "candidate_source": candidate_path,
            "version": latest.get("version"), "target": target,
            "context_package": run.get("context_package"),
            "review": latest.get("review"), "units": entries,
        }
        files[f"{folder}/section.json"] = formatted(metadata)
        record = {"section": section, "status": run.get("status"),
                  "delivered": delivered, "metadata_file": f"{folder}/section.json",
                  "units": entries}
        sections.append(record)
        prefix = "delivered" if delivered else "not_delivered"
        counts[f"{prefix}_sections"] += 1
        counts[f"{prefix}_units"] += len(units)

    inventory = {
        "result": list(data),
        "run": sorted({key for run in runs for key in run}),
        "semantic_unit": sorted(unit_fields),
    }
    index = {"source_result": str(source.resolve()),
             "source_sha256": hashlib.sha256(raw).hexdigest(),
             "counts": counts, "field_inventory": inventory, "sections": sections}
    files["index.json"] = formatted(index)
    lines = [
        "# S2 语义单元阅读索引", "",
        f"来源：`{source.resolve()}`", "",
        f"共 {counts['sections']} 个小节：正式交付 {counts['delivered_sections']} 节、"
        f"{counts['delivered_units']} 个单元；未交付 {counts['not_delivered_sections']} 节、"
        f"{counts['not_delivered_units']} 个最后版本候选单元。", "",
        "- `delivered/`：从顶层 candidate 提取的正式交付单元。",
        "- `not-delivered/`：未交付小节的最后版本候选，不作为正式交付结果。",
        "- 每个 `unit-*.json` 完整保留原单元，包含 requirement、evidence、issues。",
        "- 每节的 `section.json` 保留原文、anchors、上下文、复核意见和来源位置。",
        "- norm 的强度通过 anchor_id 查 section.json 中的 target.anchors；未向原树添加字段。",
        "- `index.json` 提供机器可读索引及逐单元的原文件 JSON Pointer。",
        "- 交付状态仅反映这次运行流程，不等同于人工语义正确性结论。", "",
        "## 按小节查看完整输出", "",
        "| 小节 | 标题 | 交付状态 | 运行状态 | 完整语义单元 | 原文及复核 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for record in sections:
        section = record["section"]
        links = " · ".join(f"[{i + 1}]({u['file']})" for i, u in enumerate(record["units"]))
        lines.append(f"| {cell(section.get('number', section['id']))} | {cell(section.get('title', ''))} "
                     f"| {'已交付' if record['delivered'] else '未交付'} | {cell(record['status'])} "
                     f"| {links or '无候选'} | [查看]({record['metadata_file']}) |")
    lines.extend(["", "## 原始 result.json 的字段", "",
                  "下列数量按字段名统计；run 字段是所有小节出现过的字段名并集，不含嵌套字段。"])
    for level, label in [("result", "顶层"), ("run", "每节运行"), ("semantic_unit", "语义单元")]:
        keys = inventory[level]
        lines.extend(["", f"### {label}：{len(keys)} 种字段", "",
                      "| 字段 | 用途 |", "| --- | --- |"])
        for key in keys:
            lines.append(f"| `{cell(key)}` | {FIELD_DESCRIPTIONS.get(key, '原文件中的附加字段，原样保留。')} |")
    files["README.md"] = "\n".join(lines) + "\n"

    destination.mkdir(parents=True, exist_ok=False)
    for name, contents in files.items():
        path = destination / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8") as stream:
            stream.write(contents)
    return index


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("result", type=Path, help="S2 section 版本的 result.json")
    parser.add_argument("--output-dir", type=Path,
                        help="新输出目录；默认是输入文件旁的 semantic-units，拒绝覆盖已有目录")
    args = parser.parse_args(argv)
    destination = args.output_dir or args.result.parent / "semantic-units"
    try:
        index = extract(args.result, destination)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"提取失败：{error}", file=sys.stderr)
        return 1
    print(formatted({"output_dir": str(destination.resolve()), **index["counts"]}), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
