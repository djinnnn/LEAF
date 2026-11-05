#!/usr/bin/env python3
"""为旧图中只有全文的 TXT 文档补充章节；不下载、不覆盖原图或已有正文。"""

import argparse
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src/rfc-preprocessor"))
from data_models import DocumentSourceFormat
from graph_loader import load_graph_json
from reference_resolver import resolve_references
from graph_export_utils import write_graph_json

# 沿用现有解析器，不另写一套章节/Block 生成规则。
spec = spec_from_file_location("supplement_rfc_parser", ROOT / "src/rfc-preprocessor/rfc-parser.py")
parser_module = module_from_spec(spec)
sys.modules[spec.name] = parser_module
spec.loader.exec_module(parser_module)


def supplement(graph, document_ids):
    """仅接受哈希与全文都吻合的本地原文件，先验证全部目标再合并。"""
    if not document_ids or len(set(document_ids)) != len(document_ids):
        raise ValueError("document IDs must be nonempty and unique")
    additions = []
    for document_id in document_ids:
        document = graph.documents[document_id]
        if document.source_format != DocumentSourceFormat.TEXT:
            raise ValueError(f"not a TXT document: {document_id}")
        if any(row.document_id == document_id
               for table in (graph.sections, graph.blocks) for row in table.values()):
            raise ValueError(f"document already has structure: {document_id}")
        parsed = parser_module.parse_rfc_file(document.source_path)
        recovered = parsed.documents.get(document_id)
        if (recovered is None or not document.sha256
                or recovered.sha256 != document.sha256 or recovered.text != document.text):
            raise ValueError(f"cached source differs from snapshot: {document_id}")
        if not parsed.sections or not parsed.blocks:
            raise ValueError(f"no recoverable body sections: {document_id}")
        for table in ("sections", "blocks"):
            if set(getattr(graph, table)) & set(getattr(parsed, table)):
                raise ValueError(f"conflicting {table}: {document_id}")
        additions.append(parsed)
    for parsed in additions:
        # 保留原 Document 和所有 anchor；新增 TXT 只充当可检索证据。
        graph.sections.update(parsed.sections)
        graph.blocks.update(parsed.blocks)
    resolve_references(graph)
    return {next(iter(g.documents)): {"sections": len(g.sections), "blocks": len(g.blocks)}
            for g in additions}


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("graph", type=Path)
    cli.add_argument("--document-id", action="append", required=True)
    cli.add_argument("--output", type=Path, required=True)
    args = cli.parse_args(argv)
    if args.output.exists():
        raise ValueError("output already exists; choose a new graph path")
    graph = load_graph_json(args.graph)
    added = supplement(graph, args.document_id)
    # 先完整序列化，再独占创建目标文件；不会覆盖并发创建的文件或旧图。
    with tempfile.TemporaryDirectory() as directory:
        temporary = Path(directory) / "graph.json"
        write_graph_json(graph, temporary)
        with args.output.open("xb") as destination:
            destination.write(temporary.read_bytes())
    print(json.dumps({"output": str(args.output), "added": added}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
