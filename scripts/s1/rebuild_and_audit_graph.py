#!/usr/bin/env python3
"""Rebuild the same local RFC sources offline and audit reference preservation.

No downloads, model calls, S2 migration, or overwriting existing outputs.
--before-fix points to a captured graph beside manifest.json and rfc-parser.py.
"""
from __future__ import annotations

import argparse
from collections import Counter
import contextlib
from dataclasses import asdict
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import re
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src/rfc-preprocessor"))
from data_models import DocumentGraph, DocumentSourceFormat
from graph_loader import load_graph_json
from reference_resolver import resolve_references
from graph_export_utils import write_graph_json

PARSER_PATH = ROOT / "src/rfc-preprocessor/rfc-parser.py"
spec = importlib.util.spec_from_file_location("rebuild_rfc_parser", PARSER_PATH)
PARSER = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = PARSER
spec.loader.exec_module(PARSER)
TABLES = ("documents", "sections", "blocks", "anchors", "references")
SUPPORT = ("src/rfc-preprocessor/data_models.py", "src/rfc-preprocessor/reference_resolver.py",
           "scripts/s1/graph_export_utils.py")
# 旧快照保留原始路径；仅映射移动位置，仍严格比较文件内容哈希。
LEGACY_SUPPORT_PATHS = {"scripts/s1/graph_export_utils.py": "scripts/rfc_graph_exporter.py"}


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_new(path, value):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


def normalize(value):
    return " ".join(value.split())


def check_sources(graph):
    records = []
    for doc in sorted(graph.documents.values(), key=lambda d: d.id):
        if not doc.sha256 or not doc.source_path.is_file() or sha(doc.source_path) != doc.sha256:
            raise ValueError(f"missing or changed local source: {doc.id}")
        records.append({"id": doc.id, "path": str(doc.source_path), "sha256": doc.sha256})
    if not records:
        raise ValueError("baseline must contain documents")
    return records


class AuditedScanner(PARSER._DocumentScanner):
    """Observe existing scanner ownership, without changing how blocks are built."""

    def _collect_annotations(self, root):
        super()._collect_annotations(root)
        self.xml_root = root


def rebuild(baseline):
    check_sources(baseline)
    graph, scanners = DocumentGraph(), []
    warnings = io.StringIO()
    with contextlib.redirect_stderr(warnings):
        for doc in sorted(baseline.documents.values(), key=lambda d: d.id):
            if doc.source_format == DocumentSourceFormat.RFCXML:
                scanner = AuditedScanner(doc.source_path, graph)
                scanner.scan()
                scanners.append(scanner)
            else:
                part = PARSER.parse_rfc_file(doc.source_path)
                for name in TABLES:
                    if set(getattr(graph, name)) & set(getattr(part, name)):
                        raise ValueError(f"duplicate records during merge: {name}")
                    getattr(graph, name).update(getattr(part, name))
        resolve_references(graph)
    if check_sources(graph) != check_sources(baseline):
        raise ValueError("rebuild changed document set or source identity")
    return graph, scanners, warnings.getvalue().splitlines()


def expected_xref(element):
    """Independent audit oracle for corpus layouts; literal expected cases live in tests.

    This does not call the parser's renderer. Invalid attributes fail the audit.
    """
    explicit = normalize("".join(element.itertext()))
    label = explicit
    if not label and element.get("format", "default") != "none":
        label = normalize(element.get("derivedContent") or element.get("target") or "")
    section = (element.get("section") or "").strip()
    if not section:
        return label
    layout = element.get("sectionFormat", "of")
    if layout == "bare":
        return section + (f" ({explicit})" if explicit else "")
    if layout not in ("of", "comma", "parens"):
        raise ValueError(f"unsupported audit layout: {layout}")
    if not label:
        return "Section " + section
    return {"of": f"Section {section} of {label}",
            "comma": f"{label}, Section {section}",
            "parens": f"{label} (Section {section})"}[layout]


def outside_category(ancestors):
    tags = {row["tag"] for row in ancestors}
    if tags & {"reference", "referencegroup", "references"}:
        return "bibliography"
    if "front" in tags:
        return "front_matter"
    if tags & {"aside", "blockquote"}:
        return "unsupported_container"
    if "name" in tags:
        return "heading"
    if "back" in tags:
        return "unscanned_back_matter"
    return "other_unmodeled_content"


def audit_references(graph, scanners):
    errors, rows, outside = [], [], []
    represented, occurrences = set(), Counter()
    for scanner in scanners:
        parents = {child: parent for parent in scanner.xml_root.iter() for child in parent}
        counters = Counter()
        for element in scanner.xml_root.iter():
            if element.tag.rsplit("}", 1)[-1] != "xref":
                continue
            node, ancestors = element, []
            while node is not None and node not in scanner._block_by_element:
                ancestors.append({"tag": node.tag.rsplit("}", 1)[-1], "pn": node.get("pn")})
                node = parents.get(node)
            if node is None:
                outside.append({"document_id": scanner.document_id, "xml": PARSER.ET.tostring(element, encoding="unicode"),
                                "ancestors": ancestors, "category": outside_category(ancestors),
                                "reason": "outside scanner Block coverage"})
                continue
            owner = scanner._block_by_element[node]
            target = (element.get("target") or "").strip()
            if not target:
                errors.append({"block": owner, "reason": "xref has no target"})
                continue
            counters[owner] += 1
            rid = f"{owner}:R{counters[owner]}"
            represented.add(rid)
            expected = expected_xref(element)
            reference = graph.references.get(rid)
            row = {"id": rid, "source_block_id": owner, "raw_target": target,
                   "target_section": (element.get("section") or "").strip() or None,
                   "section_format": element.get("sectionFormat", "of"),
                   "explicit_text": normalize("".join(element.itertext())),
                   "expected_display": expected, "actual_display": reference.display_text if reference else None,
                   "xml": PARSER.ET.tostring(element, encoding="unicode").strip()}
            rows.append(row)
            if reference is None:
                errors.append({"id": rid, "reason": "missing Reference record"})
                continue
            for field in ("source_block_id", "raw_target", "target_section"):
                if getattr(reference, field) != row[field]:
                    errors.append({"id": rid, "reason": f"source metadata mismatch: {field}"})
            if reference.display_text != expected:
                errors.append({"id": rid, "reason": "display differs from XML layout", "expected": expected})
            if expected:
                occurrences[owner, expected] += 1
            if reference.resolution_status.value == "resolved":
                resolved = graph.sections.get(reference.resolved_target_id)
                if reference.target_kind.value == "section" and (resolved is None or resolved.document_id != reference.target_document_id):
                    errors.append({"id": rid, "reason": "resolved section belongs to wrong document"})
                if re.fullmatch(r"RFC\d+", target, re.I) and reference.target_document_id != target.upper():
                    errors.append({"id": rid, "reason": "resolved external document differs from XML target"})
                if reference.target_section and resolved and resolved.number != reference.target_section.removeprefix("section-"):
                    errors.append({"id": rid, "reason": "resolved section number differs from XML section"})
    for (owner, display), count in occurrences.items():
        if normalize(graph.blocks[owner].text).count(display) < count:
            errors.append({"block": owner, "reason": "reference display missing/repeated occurrence lost in body", "display": display, "expected_occurrences": count})
    if represented != set(graph.references):
        errors.append({"reason": "XML and graph reference identities differ", "extra_graph_ids": sorted(set(graph.references)-represented)})
    return {"errors": errors, "checked_references": len(rows), "rows": rows,
            "outside_block_coverage": outside,
            "outside_block_counts": dict(Counter(row["category"] for row in outside)),
            "boundary": "Outside-Block XML references are reported, not silently counted as passed."}


def diff_graphs(before, after):
    diff = {}
    for table in TABLES:
        left, right = getattr(before, table), getattr(after, table)
        changed = []
        for identifier in sorted(set(left) & set(right)):
            a, b = asdict(left[identifier]), asdict(right[identifier])
            fields = {key: {"before": a[key], "after": b[key]} for key in a if a[key] != b[key]}
            if fields:
                changed.append({"id": identifier, "fields": fields})
        diff[table] = {"before_count": len(left), "after_count": len(right),
                       "added": sorted(set(right)-set(left)), "removed": sorted(set(left)-set(right)),
                       "changed": changed}
    return diff


def structural_audit(before, after, difference):
    errors = []
    allowed = {"documents": set(), "sections": {"title"}, "blocks": {"text"},
               "anchors": {"start_offset", "end_offset"}, "references": {"display_text"}}
    referenced_blocks = {r.source_block_id for r in after.references.values()}
    for table, value in difference.items():
        if value["added"] or value["removed"]:
            errors.append(f"reference repair changed {table} ID set")
        for row in value["changed"]:
            if set(row["fields"]) - allowed[table]:
                errors.append(f"unexpected field change: {table}/{row['id']}")
            if table == "blocks" and row["id"] not in referenced_blocks:
                errors.append(f"unexplained text change outside reference block: {row['id']}")
    for anchor in after.anchors.values():
        text = after.blocks[anchor.block_id].text
        start, end = anchor.start_offset, anchor.end_offset
        if start is None or end is None or start < 0 or end > len(text) or text[start:end] != anchor.keyword.value.replace("_", " "):
            errors.append(f"invalid normative anchor offset: {anchor.id}")
    for section in after.sections.values():
        seen, current = set(), section
        while current is not None:
            if current.id in seen:
                errors.append(f"section parent cycle: {section.id}")
                break
            seen.add(current.id)
            current = after.sections.get(current.parent_section_id)
    return errors


def verify_capture(baseline_path, before_path, baseline, before):
    manifest_path = before_path.parent / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    if manifest["baseline_sha256"] != sha(baseline_path) or manifest["graph_sha256"] != sha(before_path):
        raise ValueError("before-fix snapshot hash mismatch")
    if manifest["parser_sha256"] != sha(before_path.parent / "rfc-parser.py"):
        raise ValueError("before-fix parser snapshot hash mismatch")
    if manifest["warnings_sha256"] != sha(before_path.parent / "warnings.json"):
        raise ValueError("before-fix warning snapshot hash mismatch")
    if manifest["sources"] != check_sources(baseline) or check_sources(before) != check_sources(baseline):
        raise ValueError("before-fix snapshot uses different sources")
    support_hashes = manifest["support_sha256"]
    if any(sha(ROOT / name) != support_hashes.get(
            name, support_hashes.get(LEGACY_SUPPORT_PATHS.get(name))) for name in SUPPORT):
        raise ValueError("support implementation changed since capture")
    return manifest


def report_markdown(output, old, before, graph, validation, reference_audit, history, change):
    passed = validation["reference_repair_passed"]
    lines = ["# S1 引用修复专项验收", "",
             "结论：引用修复专项通过；已有解析覆盖局限仍需在启动 S2 前确认。" if passed else
             "结论：引用修复专项未通过；新版图保留为候选，不应据此启动 S2。", "",
             "本轮使用相同本地源文件完整重建，无下载、无模型调用，未运行 S2/S3。旧图和旧实验记录保持不变。", "",
             "| 记录 | 旧实验图 | 修复前同源重建 | 修复后新图 | 本次修改记录数 |",
             "|---|---:|---:|---:|---:|"]
    for name in TABLES:
        lines.append(f"| {name} | {len(getattr(old, name))} | {len(getattr(before, name))} | {len(getattr(graph, name))} | {len(change[name]['changed'])} |")
    lines += ["", f"引用逐项校验：{reference_audit['checked_references']} 条；错误 {len(reference_audit['errors'])} 项。",
              f"规范锚点偏移校验：{len(graph.anchors)} 条；结构和差异校验错误 {len(validation['structural_errors'])} 项。",
              f"加载及稳定导出：{validation['roundtrip_equal']}；同源重复构建：{validation['deterministic_rebuild']}。",
              f"解析警告：{len(validation['parser_warnings'])} 条；新增警告 {len(validation['new_warnings'])} 条。",
              f"XML 中未归属受支持 Block 的引用：{len(reference_audit['outside_block_coverage'])} 条，另列于 reference-audit.json；不计为已通过的引用。", "",
              f"这些引用的分类为：{json.dumps(reference_audit['outside_block_counts'], ensure_ascii=False)}。", "",
              "引用显示格式依据：[IETF RFCXML vocabulary](https://authors.ietf.org/en/rfcxml-vocabulary#xref)。", "",
              "## 核心原文对照", ""]
    def safe(value):
        return value.replace("|", "&#124;").replace("\n", "<br>")
    examples = ["RFC9250:section-4.5-4.1", "RFC9250:section-4.5-4.2"]
    for layout in ("of", "comma", "parens", "bare"):
        candidates = [r for r in reference_audit["rows"] if r["target_section"] and r["section_format"] == layout]
        if candidates:
            examples.append(candidates[0]["source_block_id"])
    explicit = next((r for r in reference_audit["rows"] if r["target_section"] and r["explicit_text"]), None)
    if explicit:
        examples.append(explicit["source_block_id"])
    for bid in dict.fromkeys(examples):
        if bid not in graph.blocks:
            continue
        lines += [f"### {bid}", "", "| 版本 | 正文 |", "|---|---|"]
        for label, current in (("旧实验图", old), ("修复前当前解析器", before), ("修复后", graph)):
            lines.append(f"| {label} | {safe(current.blocks[bid].text) if bid in current.blocks else '无此记录'} |")
        lines += ["", "| XML 引用（原始属性） | 新显示文本 | 原始目标 | 章节 | 解析目标 |", "|---|---|---|---|---|"]
        for row in reference_audit["rows"]:
            if row["source_block_id"] == bid:
                reference = graph.references[row["id"]]
                lines.append(f"| `{safe(row['xml'])}` | {safe(reference.display_text or '')} | {safe(reference.raw_target)} | {reference.target_section or '—'} | {reference.resolved_target_id or reference.resolution_status.value} |")
        lines.append("")
    lines += ["## 既有局限与下一步", "",
              "本次不修复已有的 aside、blockquote 等解析覆盖问题，也不扩展引用闭包或猜测外部目标。未解析引用保持真实状态：", "",
              "| 解析状态 | 数量 |", "|---|---:|"]
    for status, count in sorted(Counter(r.resolution_status.value for r in graph.references.values()).items()):
        lines.append(f"| {status} | {count} |")
    lines += ["", "警告逐条记录：", ""]
    lines += [f"- `{warning}`" for warning in validation["parser_warnings"]]
    if not passed:
        lines += ["", "未通过项：", "", "```json", json.dumps(validation, ensure_ascii=False, indent=2), "```"]
    lines += ["", "变化详情见 historical-diff.json（旧图至修复前同源重建）与 repair-diff.json（本次引用修复）。输入和实现哈希见 manifest.json。",
              "本阶段交付后停在 S1 审核点。专项通过不等于完整 S1 验收，也不自动授权启动 S2；应先确认既有局限对后续提取的影响。"]
    (output / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--baseline", type=Path, required=True)
    cli.add_argument("--before-fix", type=Path, required=True)
    cli.add_argument("--output-dir", type=Path, required=True)
    args = cli.parse_args(argv)
    if args.output_dir.exists():
        raise ValueError("output directory already exists")
    baseline, before = load_graph_json(args.baseline), load_graph_json(args.before_fix)
    capture = verify_capture(args.baseline, args.before_fix, baseline, before)
    graph, scanners, warnings = rebuild(baseline)
    audit = audit_references(graph, scanners)
    historical, change = diff_graphs(baseline, before), diff_graphs(before, graph)
    # Diff values here are scalar/tuple/str-enum; Path only exists in unchanged documents.
    errors = structural_audit(before, graph, change)
    old_warnings = json.loads((args.before_fix.parent / "warnings.json").read_text())
    new_warnings = list((Counter(warnings) - Counter(old_warnings)).elements())
    args.output_dir.mkdir(parents=True, exist_ok=False)
    write_graph_json(graph, args.output_dir / "document-graph.json")
    restored = load_graph_json(args.output_dir / "document-graph.json")
    second, _, second_warnings = rebuild(baseline)
    with tempfile.TemporaryDirectory() as directory:
        a, b = Path(directory) / "roundtrip.json", Path(directory) / "repeat.json"
        write_graph_json(restored, a)
        write_graph_json(second, b)
        roundtrip = restored == graph and sha(a) == sha(args.output_dir / "document-graph.json")
        deterministic = sha(a) == sha(b) and warnings == second_warnings
    # Source identities are checked again after both builds, before acceptance.
    source_records = check_sources(baseline)
    validation = {"reference_repair_passed": not audit["errors"] and not errors and not new_warnings and roundtrip and deterministic,
                  "structural_errors": errors, "reference_error_count": len(audit["errors"]),
                  "roundtrip_equal": roundtrip, "deterministic_rebuild": deterministic,
                  "parser_warnings": warnings, "new_warnings": new_warnings,
                  "full_s1_acceptance": "pending_review_of_existing_limitations", "s2_run": False, "s3_run": False}
    implementation = [PARSER_PATH, Path(__file__).resolve(), *(ROOT / name for name in SUPPORT), ROOT / "src/rfc-preprocessor/graph_loader.py"]
    manifest = {"baseline_graph": str(args.baseline.resolve()), "baseline_sha256": sha(args.baseline),
                "before_fix_graph_sha256": sha(args.before_fix), "before_fix_capture": capture,
                "new_graph_sha256": sha(args.output_dir / "document-graph.json"), "sources": source_records,
                "implementation_sha256": {str(p.relative_to(ROOT)): sha(p) for p in implementation},
                "command": list(argv) if argv is not None else sys.argv[1:],
                "network_used": False, "model_calls": 0}
    for name, value in (("manifest.json", manifest), ("historical-diff.json", historical),
                        ("repair-diff.json", change), ("reference-audit.json", audit), ("validation.json", validation)):
        write_new(args.output_dir / name, value)
    for source in implementation:
        destination = args.output_dir / "implementation" / source.relative_to(ROOT)
        destination.parent.mkdir(parents=True, exist_ok=True)
        with destination.open("xb") as stream:
            stream.write(source.read_bytes())
    report_markdown(args.output_dir, baseline, before, graph, validation, audit, historical, change)
    print(json.dumps({"status": "reference_repair_passed" if validation["reference_repair_passed"] else "candidate_failed_validation",
                      "output_dir": str(args.output_dir), "counts": {name: len(getattr(graph, name)) for name in TABLES},
                      "reference_errors": len(audit["errors"]), "structural_errors": len(errors)}))
    return 0 if validation["reference_repair_passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
