#!/usr/bin/env python3
"""Create a small offline S2 JSON/DSL comparison with exact round-trip checks."""

import argparse
from copy import deepcopy
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
for folder in ("src", "src/s3", "src/requirement-extraction"):
    sys.path.insert(0, str(ROOT / folder))

from requirement_dsl import render_unit, restore_unit, unit_metadata
from structured_input import digest, index_unit, load_structured
from structured_requirement import validate_candidate


def formatted(value):
    return json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n"


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def preview(source, destination, unit_ids, graph_path=None):
    """Validate selected exports, prepare everything in memory, then write anew."""
    if destination.exists():
        raise ValueError("output directory already exists")
    packet = load_structured(source, unit_ids, graph_path)
    units = {u["semantic_unit_id"]: u for u in packet["units"]}
    sources = {s["source_id"]: s["text"] for s in packet["sources"]}
    files, records = {}, []
    report = [
        "S2 声明式要求 DSL v1：离线开发对比",
        "只转换已保存的表示，不调用模型，不重新判断 RFC 解释是否正确。",
        "DSL 保存 ID、要求树和规范词；metadata.json 保存来源、证据和未解决项。",
        "行数与字符数只比较语义正文，不代表完整文件或模型 token 的压缩率。",
        "新增产物不是 S3 正式输入；原始 S2 文件保持不变。", "",
    ]
    for number, uid in enumerate(unit_ids, 1):
        unit = units[uid]
        before = deepcopy(unit)
        text, metadata = render_unit(unit), unit_metadata(unit)
        restored = restore_unit(text, metadata)
        validate_candidate({k: restored[k] for k in ("requirement", "evidence", "issues")},
                           sources=sources)
        if canonical(restored) != canonical(unit):
            raise ValueError("round trip changed the unit")
        if index_unit(restored, "preview") != index_unit(unit, "preview"):
            raise ValueError("round trip changed S3 scope references")
        if unit != before:
            raise ValueError("preview mutated the input")
        core = formatted({"semantic_unit_id": uid,
                          "normative_keyword": unit["provenance"]["normative_keyword"],
                          "requirement": unit["requirement"]})
        stem = f"{number:02d}"
        names = {"before": stem + ".before.json", "dsl": stem + ".s2dsl",
                 "metadata": stem + ".metadata.json", "restored": stem + ".restored.json"}
        files.update({names["before"]: formatted(unit), names["dsl"]: text,
                      names["metadata"]: formatted(metadata), names["restored"]: formatted(restored)})
        measurements = {"json_lines": len(core.splitlines()), "dsl_lines": len(text.splitlines()),
                        "json_characters": len(core), "dsl_characters": len(text)}
        records.append({"unit_id": uid, "files": names, "semantic_body_size": measurements,
                        "unit_roundtrip_equal": True, "evidence_valid": True,
                        "s3_index_equal": True})
        report.extend([
            f"样例 {number}: {uid}",
            "原文引证：",
            *[f"  {e['path']} | {e['source_id']} | {e['quote']}" for e in unit["evidence"]],
            "转换前（完整 unit JSON）：", formatted(unit),
            "转换后（语义正文 DSL，证据与来源见对应 metadata.json）：", text,
            "验证：完整 unit 往返一致；证据校验通过；S3 作用域索引一致。",
            f"语义正文：{measurements['json_lines']} → {measurements['dsl_lines']} 行；"
            f"{measurements['json_characters']} → {measurements['dsl_characters']} 字符。", "",
        ])
    if digest(source.read_bytes()) != packet["source_s2_sha256"]:
        raise ValueError("source changed during preview")
    manifest = {
        "purpose": "development_dsl_roundtrip_preview", "dsl_version": 1,
        "source_s2": str(source.resolve()), "source_s2_sha256": packet["source_s2_sha256"],
        "source_graph_sha256": packet["source_graph_sha256"],
        "selected_unit_ids": unit_ids, "model_calls": 0,
        "implementation_sha256": {name: digest((ROOT / name).read_bytes()) for name in (
            "src/requirement-extraction/requirement_dsl.py", "scripts/s2/preview_requirement_dsl.py")},
        "command": sys.argv, "samples": records,
        "boundary": "Representation round trip only; no new semantic acceptance or S3 execution.",
    }
    files["manifest.json"] = formatted(manifest)
    files["comparison.txt"] = "\n".join(report)
    destination.mkdir(parents=True, exist_ok=False)
    for name, contents in files.items():
        with (destination / name).open("x", encoding="utf-8") as stream:
            stream.write(contents)
    return manifest


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("s2_json", type=Path)
    parser.add_argument("--unit-id", action="append", required=True)
    parser.add_argument("--graph", type=Path)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        manifest = preview(args.s2_json, args.output_dir, args.unit_id, args.graph)
    except (ValueError, KeyError, TypeError, OSError) as error:
        print(f"DSL preview failed ({type(error).__name__}): {error}", file=sys.stderr)
        return 1
    print(json.dumps({"samples": len(manifest["samples"]), "roundtrip": "passed",
                      "output_dir": str(args.output_dir)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
