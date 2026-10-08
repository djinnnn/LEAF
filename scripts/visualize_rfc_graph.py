#!/usr/bin/env python3
"""从 DocumentGraph JSON 生成论文友好的 Document 依赖 SVG。"""

from __future__ import annotations

import argparse
from collections import Counter
from html import escape
import json
import math
from pathlib import Path
from typing import Sequence
import sys


# 固定画布和节点尺寸，使同一份 JSON 每次产生相同布局的静态图片。
SVG_WIDTH = 1600
SVG_HEIGHT = 1450
GRAPH_CENTER = (SVG_WIDTH / 2, 770.0)
ROOT_SIZE = (220.0, 82.0)
DOCUMENT_SIZE = (190.0, 66.0)


def render_dependency_svg(
    json_path: Path,
    output_path: Path,
    *,
    root_document_id: str,
) -> None:
    """读取 schema v2 图快照，并绘制根 RFC 的第一层 Document 依赖。"""

    # 展示脚本只接受已经存在的路径，不创建目录或参与主流程数据管理。
    if not json_path.is_file():
        raise ValueError(f"graph JSON does not exist: {json_path}")
    if not output_path.parent.is_dir():
        raise ValueError(f"output directory does not exist: {output_path.parent}")

    # JSON 解析和 schema 检查在绘图前完成，避免生成看似正常但字段不兼容的图片。
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    if payload.get("schema_version") != 2:
        raise ValueError(
            "visualizer requires DocumentGraph JSON schema_version=2, "
            f"got {payload.get('schema_version')!r}"
        )

    # Document、Block 和 Reference 是生成依赖关系所需的唯一三类记录。
    documents = {
        document["id"]: document
        for document in payload.get("documents", [])
    }
    blocks = {
        block["id"]: block
        for block in payload.get("blocks", [])
    }
    references = payload.get("references", [])
    if root_document_id not in documents:
        raise ValueError(f"root document is not in graph: {root_document_id}")

    # 统计每个 Document 的结构规模，直接使用 JSON 中已经确定的归属关系。
    section_counts = Counter(
        section["document_id"]
        for section in payload.get("sections", [])
    )
    block_counts = Counter(
        block["document_id"]
        for block in blocks.values()
    )

    # 只聚合根 RFC 发出的、目标已包含在当前 JSON 中的跨 Document 引用。
    dependency_counts: Counter[str] = Counter()
    for reference in references:
        source_block = blocks.get(reference["source_block_id"])
        target_document_id = reference.get("target_document_id")
        if source_block is None or source_block["document_id"] != root_document_id:
            continue
        if target_document_id not in documents or target_document_id == root_document_id:
            continue
        dependency_counts[target_document_id] += 1

    # RFC 编号排序使布局与输入 JSON 的记录顺序无关，便于论文版本比较。
    target_ids = sorted(dependency_counts, key=_rfc_sort_key)
    positions = _radial_layout(target_ids)

    # 边先绘制、节点后绘制，使箭头不会覆盖节点文字和边框。
    edge_svg = "".join(
        _render_edge(
            GRAPH_CENTER,
            positions[target_id],
            dependency_counts[target_id],
        )
        for target_id in target_ids
    )

    # 根节点使用深色突出显示，第一层节点按 RFCXML/TXT 来源区分填充色。
    root_svg = _render_document_node(
        root_document_id,
        documents[root_document_id],
        GRAPH_CENTER,
        section_counts[root_document_id],
        block_counts[root_document_id],
        is_root=True,
    )
    target_svg = "".join(
        _render_document_node(
            target_id,
            documents[target_id],
            positions[target_id],
            section_counts[target_id],
            block_counts[target_id],
            is_root=False,
        )
        for target_id in target_ids
    )

    # 标题、图例和绘图元素共同写入单个离线 SVG，不引用脚本、在线字体或外部资源。
    title = f"{root_document_id} First-Level RFC Dependencies"
    svg = _svg_document(
        title=title,
        source_name=json_path.name,
        dependency_count=len(target_ids),
        edge_svg=edge_svg,
        node_svg=root_svg + target_svg,
    )
    output_path.write_text(svg, encoding="utf-8")


def _radial_layout(document_ids: list[str]) -> dict[str, tuple[float, float]]:
    """把最多 30 个第一层 Document 确定性地放置在一到两个同心圆上。"""

    # 18 个以内使用单环；更多节点把多出的部分放入内环，外环最多保留 18 个。
    if len(document_ids) <= 18:
        rings = [(document_ids, 500.0)]
    else:
        inner_count = len(document_ids) - 18
        rings = [
            (document_ids[:inner_count], 330.0),
            (document_ids[inner_count:], 570.0),
        ]

    # 每一环从正上方开始均匀排布，避免依赖随机图布局造成论文图片漂移。
    positions: dict[str, tuple[float, float]] = {}
    center_x, center_y = GRAPH_CENTER
    for ring_ids, radius in rings:
        count = len(ring_ids)
        for index, document_id in enumerate(ring_ids):
            angle = -math.pi / 2 + 2 * math.pi * index / count
            positions[document_id] = (
                center_x + radius * math.cos(angle),
                center_y + radius * math.sin(angle),
            )
    return positions


def _render_edge(
    source: tuple[float, float],
    target: tuple[float, float],
    reference_count: int,
) -> str:
    """绘制根 Document 到第一层 Document 的聚合 Reference 边。"""

    # 线段从两个矩形边缘开始和结束，避免箭头穿过节点内部。
    start_x, start_y, end_x, end_y = _rectangle_edge_points(
        source,
        ROOT_SIZE,
        target,
        DOCUMENT_SIZE,
    )

    # 数量标签靠近目标节点，并用白色描边保证它在线条密集处仍可阅读。
    direction_x = target[0] - source[0]
    direction_y = target[1] - source[1]
    distance = math.hypot(direction_x, direction_y)
    unit_x = direction_x / distance
    unit_y = direction_y / distance
    label_x = end_x - unit_x * 22
    label_y = end_y - unit_y * 22
    return f"""
    <line class="dependency-edge"
          x1="{start_x:.1f}" y1="{start_y:.1f}"
          x2="{end_x:.1f}" y2="{end_y:.1f}"
          marker-end="url(#arrow)" />
    <text class="edge-count" x="{label_x:.1f}" y="{label_y:.1f}">×{reference_count}</text>
    """


def _rectangle_edge_points(
    source: tuple[float, float],
    source_size: tuple[float, float],
    target: tuple[float, float],
    target_size: tuple[float, float],
) -> tuple[float, float, float, float]:
    """计算两个轴对齐矩形之间、不穿过节点内部的线段端点。"""

    # 从中心方向向量求与源矩形边界相交的比例。
    delta_x = target[0] - source[0]
    delta_y = target[1] - source[1]
    source_scale = min(
        source_size[0] / 2 / abs(delta_x) if delta_x else math.inf,
        source_size[1] / 2 / abs(delta_y) if delta_y else math.inf,
    )
    start_x = source[0] + delta_x * source_scale
    start_y = source[1] + delta_y * source_scale

    # 目标端使用反方向上的矩形边界交点，为箭头预留清晰落点。
    target_scale = min(
        target_size[0] / 2 / abs(delta_x) if delta_x else math.inf,
        target_size[1] / 2 / abs(delta_y) if delta_y else math.inf,
    )
    end_x = target[0] - delta_x * target_scale
    end_y = target[1] - delta_y * target_scale
    return start_x, start_y, end_x, end_y


def _render_document_node(
    document_id: str,
    document: dict[str, object],
    center: tuple[float, float],
    section_count: int,
    block_count: int,
    *,
    is_root: bool,
) -> str:
    """绘制一个带来源格式与结构规模的 Document 节点。"""

    # 根节点尺寸和样式独立；普通节点根据 source_format 区分结构化与全文来源。
    width, height = ROOT_SIZE if is_root else DOCUMENT_SIZE
    x = center[0] - width / 2
    y = center[1] - height / 2
    source_format = str(document.get("source_format", "unknown"))
    css_class = "root-node" if is_root else f"document-node {source_format}-node"
    detail = f"{source_format.upper()} · {section_count} sections · {block_count} blocks"
    return f"""
    <g class="{escape(css_class, quote=True)}">
      <rect x="{x:.1f}" y="{y:.1f}" width="{width:.1f}" height="{height:.1f}" rx="12" />
      <text class="document-id" x="{center[0]:.1f}" y="{center[1] - 5:.1f}">{escape(document_id)}</text>
      <text class="document-detail" x="{center[0]:.1f}" y="{center[1] + 18:.1f}">{escape(detail)}</text>
    </g>
    """


def _svg_document(
    *,
    title: str,
    source_name: str,
    dependency_count: int,
    edge_svg: str,
    node_svg: str,
) -> str:
    """包装完整、可独立打开和用于论文排版的 SVG 文档。"""

    # 所有样式内嵌并采用系统无衬线字体，避免论文构建依赖在线资源。
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg"
     width="{SVG_WIDTH}" height="{SVG_HEIGHT}"
     viewBox="0 0 {SVG_WIDTH} {SVG_HEIGHT}"
     role="img" aria-labelledby="title description">
  <title id="title">{escape(title)}</title>
  <desc id="description">Document dependency graph generated from {escape(source_name)}.</desc>
  <defs>
    <marker id="arrow" markerWidth="8" markerHeight="8" refX="7" refY="4"
            orient="auto" markerUnits="strokeWidth">
      <path d="M 0 0 L 8 4 L 0 8 z" fill="#6b7280" />
    </marker>
    <style>
      text {{ font-family: Arial, Helvetica, sans-serif; fill: #17202a; }}
      .figure-title {{ font-size: 30px; font-weight: 700; text-anchor: middle; }}
      .figure-subtitle {{ font-size: 15px; fill: #64748b; text-anchor: middle; }}
      .dependency-edge {{ stroke: #94a3b8; stroke-width: 1.8; fill: none; }}
      .edge-count {{
        font-size: 13px; font-weight: 700; text-anchor: middle;
        paint-order: stroke; stroke: white; stroke-width: 5px; stroke-linejoin: round;
      }}
      .document-node rect {{ stroke: #64748b; stroke-width: 1.5; }}
      .rfcxml-node rect {{ fill: #dceefa; }}
      .text-node rect {{ fill: #fff0c2; }}
      .root-node rect {{ fill: #235789; stroke: #173b5e; stroke-width: 2.2; }}
      .root-node text {{ fill: white; }}
      .document-id {{ font-size: 17px; font-weight: 700; text-anchor: middle; }}
      .document-detail {{ font-size: 11px; text-anchor: middle; }}
      .legend-label {{ font-size: 14px; }}
      .legend-outline {{ stroke: #64748b; stroke-width: 1.2; }}
    </style>
  </defs>
  <rect width="100%" height="100%" fill="white" />
  <text class="figure-title" x="{SVG_WIDTH / 2:.1f}" y="48">{escape(title)}</text>
  <text class="figure-subtitle" x="{SVG_WIDTH / 2:.1f}" y="76">
    {dependency_count} loaded first-level RFC documents · source: {escape(source_name)}
  </text>
  <g class="legend" transform="translate(515 100)">
    <rect class="legend-outline" x="0" y="0" width="24" height="18" rx="4" fill="#235789" />
    <text class="legend-label" x="34" y="14">Root RFC</text>
    <rect class="legend-outline" x="150" y="0" width="24" height="18" rx="4" fill="#dceefa" />
    <text class="legend-label" x="184" y="14">RFCXML</text>
    <rect class="legend-outline" x="300" y="0" width="24" height="18" rx="4" fill="#fff0c2" />
    <text class="legend-label" x="334" y="14">Full-text fallback</text>
  </g>
  <g class="edges">{edge_svg}</g>
  <g class="nodes">{node_svg}</g>
</svg>
"""


def _rfc_sort_key(document_id: str) -> tuple[int, str]:
    """按 RFC 数字排序，非标准 ID 稳定地放在末尾。"""

    # 正常 RFC ID 使用数字顺序；异常 ID 不让展示脚本失败，而是按文本排序。
    suffix = document_id.removeprefix("RFC")
    if suffix.isdigit():
        return int(suffix), document_id
    return sys.maxsize, document_id


def _build_argument_parser() -> argparse.ArgumentParser:
    """定义独立展示脚本的命令行参数。"""

    # 输入和输出路径都由调用者明确提供，脚本不会猜测主流程 artifact 位置。
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("json", type=Path, help="DocumentGraph schema v2 JSON")
    parser.add_argument(
        "--output",
        required=True,
        type=Path,
        help="output SVG path; its parent directory must already exist",
    )
    parser.add_argument(
        "--root",
        default="RFC9250",
        help="root document ID to visualize (default: RFC9250)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """执行 JSON 到 SVG 的纯展示流程。"""

    # 所有输入错误统一显示为简短消息并返回非零退出码，方便命令行使用。
    args = _build_argument_parser().parse_args(argv)
    try:
        render_dependency_svg(
            args.json.resolve(),
            args.output.resolve(),
            root_document_id=args.root,
        )
    except (OSError, ValueError, json.JSONDecodeError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1

    # 成功时只报告产物路径，不输出或修改主流程中的任何图数据。
    print(f"SVG visualization: {args.output.resolve()}")
    return 0


# 仅直接运行时生成图片，导入模块不会读取 JSON 或写入文件。
if __name__ == "__main__":
    raise SystemExit(main())
