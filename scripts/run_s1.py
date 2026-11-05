#!/usr/bin/env python3
"""解析一份 RFCXML，并以可读摘要展示生成的 DocumentGraph。"""

from __future__ import annotations

import argparse
from collections import Counter
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import ModuleType
from typing import Sequence
import sys


# 从脚本位置确定仓库路径，使脚本不依赖调用时的工作目录。
REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
PREPROCESSOR_DIR = REPOSITORY_ROOT / "src" / "rfc-preprocessor"
RFCXML_DIR = REPOSITORY_ROOT / "corpus" / "rfcxml"
REFERENCE_XML_DIR = RFCXML_DIR / "reference"
DEFAULT_XML_PATH = RFCXML_DIR / "doq" / "rfc9250.xml"

# 当前源码目录带有连字符，不能作为普通 Python package 导入；先让其中的
# data_models 等模块可被解析器和引用解析器正常找到。
if str(PREPROCESSOR_DIR) not in sys.path:
    sys.path.insert(0, str(PREPROCESSOR_DIR))


def _load_module(name: str, path: Path) -> ModuleType:
    """从明确路径加载当前尚未打包的预处理模块。"""

    # 显式检查 spec，避免模块路径错误时产生难以理解的 AttributeError。
    spec = spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load module from {path}")

    # 在执行前登记模块，保证模块内部的标准导入行为与正常 import 一致。
    module = module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


# 加载现有实现；本脚本只负责组合和展示，不重复 RFCXML 解析或引用解析逻辑。
RFC_PARSER = _load_module("rfc_parser", PREPROCESSOR_DIR / "rfc-parser.py")
REFERENCE_RESOLVER = _load_module(
    "reference_resolver",
    PREPROCESSOR_DIR / "reference_resolver.py",
)
RFC_FETCHER = _load_module(
    "rfc_fetcher",
    PREPROCESSOR_DIR / "rfc_fetcher.py",
)
GRAPH_VISUALIZER = _load_module(
    "graph_html_utils",
    REPOSITORY_ROOT / "scripts" / "s1" / "graph_html_utils.py",
)
GRAPH_EXPORTER = _load_module(
    "graph_export_utils",
    REPOSITORY_ROOT / "scripts" / "s1" / "graph_export_utils.py",
)

# 下载器只负责 reference 专用缓存；根目录中已有的 RFC 由下面的查找函数复用。
REFERENCE_FETCHER = RFC_FETCHER.RFCXMLFetcher(REFERENCE_XML_DIR)


def _get_reference_xml(document_id: str) -> Path:
    """优先返回 corpus 已有 RFCXML，否则下载到 reference 目录。"""

    # 已知 RFC 可能已经作为实验输入放在 rfcxml 根目录，直接复用以避免重复下载。
    existing_path = RFCXML_DIR / f"{document_id.lower()}.xml"
    if existing_path.is_file():
        return existing_path

    # reference 缓存检查、下载校验和原子写入统一交给现有 RFCXMLFetcher。
    return REFERENCE_FETCHER.get_or_download(document_id)


def _preview(text: str, limit: int = 100) -> str:
    """把多行文本压缩成适合终端展示的短预览。"""

    # artwork 和 sourcecode 可能包含换行；展示时统一为空格并限制总长度。
    normalized = " ".join(text.split())
    if len(normalized) <= limit:
        return normalized
    return normalized[: limit - 3] + "..."


def _print_samples(title: str, rows: list[str], limit: int) -> None:
    """打印一类图记录的前若干个样例。"""

    # 空类别仍显示标题，方便快速区分“没有数据”和“脚本没有执行该步骤”。
    print(f"\n{title} (showing {min(len(rows), limit)} of {len(rows)}):")
    for row in rows[:limit]:
        print(f"  {row}")


def inspect_graph(
    xml_path: Path,
    sample_limit: int,
    html_path: Path | None = None,
    json_path: Path | None = None,
    dot_path: Path | None = None,
    section_selector: str | None = None,
) -> None:
    """解析 RFCXML、解析本地图引用，并打印图摘要与样例。"""

    # S0 解析负责生成 Document、Section、Block、BCP14Anchor 和 Reference。
    graph = RFC_PARSER.parse_rfc_file(xml_path)

    # 仅以主 RFC 初次产生的引用作为扩展起点，保证新增 RFC 的引用不会进入第二层。
    primary_reference_ids = tuple(graph.references)
    loaded_document_ids = REFERENCE_RESOLVER.expand_reference_closure(
        graph,
        primary_reference_ids,
        fetch_document=_get_reference_xml,
        parse_document=RFC_PARSER.parse_rfc_file,
        max_depth=1,
        max_documents=len(primary_reference_ids),
    )

    # 扩展完成后统一统计最终状态，此时第一层 RFC 目标应已绑定到图中节点。
    reference_statuses = REFERENCE_RESOLVER.resolve_references(graph)

    # CONTAINS 与 NEXT 由外键和 position 派生，因此这里只统计而不新增冗余边对象。
    top_level_sections = sum(
        section.parent_section_id is None for section in graph.sections.values()
    )
    nested_sections = len(graph.sections) - top_level_sections
    contains_edges = len(graph.sections) + len(graph.blocks)
    blocks_per_section = Counter(block.section_id for block in graph.blocks.values())
    next_edges = sum(max(count - 1, 0) for count in blocks_per_section.values())
    reference_edges = sum(
        reference.resolved_target_id is not None
        for reference in graph.references.values()
    )

    # 汇总各类记录，让一次运行即可确认解析规模和引用解析状态。
    block_kinds = Counter(block.kind.value for block in graph.blocks.values())
    print(f"RFCXML: {xml_path}")
    print(f"first-level RFC documents loaded: {len(loaded_document_ids)}")
    print(
        "nodes/records: "
        f"documents={len(graph.documents)} "
        f"sections={len(graph.sections)} "
        f"blocks={len(graph.blocks)} "
        f"anchors={len(graph.anchors)} "
        f"references={len(graph.references)}"
    )
    print(
        "derived edges: "
        f"contains={contains_edges} "
        f"section_contains_section={nested_sections} "
        f"next={next_edges} "
        f"references={reference_edges}"
    )
    print(f"block kinds: {dict(sorted(block_kinds.items()))}")
    print(
        "reference status: "
        + str(
            {
                status.value: count
                for status, count in sorted(
                    reference_statuses.items(),
                    key=lambda item: item[0].value,
                )
            }
        )
    )

    # Section 样例展示层级归属和 RFC 中的章节编号。
    section_rows = [
        f"{section.id} number={section.number!r} "
        f"parent={section.parent_section_id!r} title={section.title!r}"
        for section in graph.sections.values()
    ]
    _print_samples("Sections", section_rows, sample_limit)

    # Block 样例展示规范化类型、层级位置和送入后续流程的文本。
    block_rows = [
        f"{block.id} section={block.section_id} position={block.position} "
        f"kind={block.kind.value} text={_preview(block.text)!r}"
        for block in graph.blocks.values()
    ]
    _print_samples("Blocks", block_rows, sample_limit)

    # Anchor 样例用于确认 BCP14 关键词已定位到具体 Block 和文本 offset。
    anchor_rows = [
        f"{anchor.id} block={anchor.block_id} keyword={anchor.keyword.value} "
        f"offset=[{anchor.start_offset}, {anchor.end_offset})"
        for anchor in graph.anchors.values()
    ]
    _print_samples("BCP14 anchors", anchor_rows, sample_limit)

    # Reference 样例同时展示原始 xref 与确定性解析后的图目标。
    reference_rows = [
        f"{reference.id} source={reference.source_block_id} "
        f"raw_target={reference.raw_target!r} "
        f"status={reference.resolution_status.value} "
        f"resolved_target={reference.resolved_target_id!r}"
        for reference in graph.references.values()
    ]
    _print_samples("References", reference_rows, sample_limit)

    # HTML 输出是显式可选项；未提供路径时保持原有纯终端行为。
    if html_path is not None:
        GRAPH_VISUALIZER.write_graph_html(graph, html_path)
        print(f"\nHTML visualization: {html_path}")

    # JSON 保存完整规范化记录，作为后续 agent 和调试工具的数据交换格式。
    if json_path is not None:
        GRAPH_EXPORTER.write_graph_json(graph, json_path)
        print(f"JSON graph: {json_path}")

    # DOT 表达显式节点—边关系；section selector 只限制 DOT 的展示范围。
    if dot_path is not None:
        GRAPH_EXPORTER.write_graph_dot(
            graph,
            dot_path,
            section_selector=section_selector,
        )
        print(f"DOT graph: {dot_path}")


def _build_argument_parser() -> argparse.ArgumentParser:
    """定义查看脚本的命令行参数。"""

    # 默认使用当前第一版验证目标 RFC9250，同时允许显式传入任意 RFCXML。
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "xml",
        nargs="?",
        type=Path,
        default=DEFAULT_XML_PATH,
        help=f"RFCXML path (default: {DEFAULT_XML_PATH})",
    )
    parser.add_argument(
        "--samples",
        type=int,
        default=3,
        help="number of sample records to show for each category (default: 3)",
    )
    parser.add_argument(
        "--html",
        type=Path,
        help="write a self-contained HTML graph visualization to this path",
    )
    parser.add_argument(
        "--json",
        dest="json_path",
        type=Path,
        help="write the complete normalized DocumentGraph as JSON",
    )
    parser.add_argument(
        "--dot",
        type=Path,
        help="write the complete graph or a selected Section subtree as DOT",
    )
    parser.add_argument(
        "--section",
        help="limit DOT output by Section ID, number, or RFCXML anchor",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """执行命令行查看流程，并把输入错误转为简洁的终端消息。"""

    # 参数先做本地校验，避免负数导致含义不清楚的切片结果。
    args = _build_argument_parser().parse_args(argv)
    if args.samples < 0:
        print("error: --samples must be non-negative", file=sys.stderr)
        return 2
    if args.section is not None and args.dot is None:
        print("error: --section requires --dot", file=sys.stderr)
        return 2

    # 将解析错误收敛为非零退出码，方便未来在自动化脚本中调用。
    try:
        # 相对输出路径按照当前调用目录解析，并传给可视化模块进行安全检查。
        html_path = args.html.resolve() if args.html is not None else None
        json_path = args.json_path.resolve() if args.json_path is not None else None
        dot_path = args.dot.resolve() if args.dot is not None else None
        inspect_graph(
            args.xml.resolve(),
            args.samples,
            html_path,
            json_path,
            dot_path,
            args.section,
        )
    except (OSError, RuntimeError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


# 仅直接执行该文件时启动 CLI，导入时不会产生解析或终端输出副作用。
if __name__ == "__main__":
    raise SystemExit(main())
