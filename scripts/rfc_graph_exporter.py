"""将 DocumentGraph 导出为稳定 JSON 或 Graphviz DOT。"""

from __future__ import annotations

from collections import defaultdict
import json
from pathlib import Path

from data_models import Block, DocumentGraph, Section


def write_graph_json(graph: DocumentGraph, output_path: Path) -> None:
    """将 DocumentGraph 的规范化记录完整写入 JSON。"""

    # 输出目录必须显式存在，避免路径拼写错误时创建意外目录树。
    _validate_output_path(output_path)

    # 每类记录按 ID 排序，使相同输入总能产生顺序稳定、便于 diff 的文件。
    payload = {
        "schema_version": 2,
        "documents": [
            {
                "id": document.id,
                "source_path": str(document.source_path),
                "source_format": document.source_format.value,
                "title": document.title,
                "sha256": document.sha256,
                "text": document.text,
            }
            for document in sorted(graph.documents.values(), key=lambda item: item.id)
        ],
        "sections": [
            {
                "id": section.id,
                "document_id": section.document_id,
                "title": section.title,
                "order": section.order,
                "parent_section_id": section.parent_section_id,
                "number": section.number,
                "anchor": section.anchor,
            }
            for section in sorted(graph.sections.values(), key=lambda item: item.id)
        ],
        "blocks": [
            {
                "id": block.id,
                "document_id": block.document_id,
                "section_id": block.section_id,
                "kind": block.kind.value,
                "text": block.text,
                "position": list(block.position),
                "xml_pn": block.xml_pn,
                "xml_anchor": block.xml_anchor,
                "structural_group_id": block.structural_group_id,
            }
            for block in sorted(graph.blocks.values(), key=lambda item: item.id)
        ],
        "anchors": [
            {
                "id": anchor.id,
                "block_id": anchor.block_id,
                "keyword": anchor.keyword.value,
                "start_offset": anchor.start_offset,
                "end_offset": anchor.end_offset,
            }
            for anchor in sorted(graph.anchors.values(), key=lambda item: item.id)
        ],
        "references": [
            {
                "id": reference.id,
                "source_block_id": reference.source_block_id,
                "raw_target": reference.raw_target,
                "target_section": reference.target_section,
                "display_text": reference.display_text,
                "start_offset": reference.start_offset,
                "end_offset": reference.end_offset,
                "resolution_status": reference.resolution_status.value,
                "target_kind": (
                    reference.target_kind.value
                    if reference.target_kind is not None
                    else None
                ),
                "target_document_id": reference.target_document_id,
                "resolved_target_id": reference.resolved_target_id,
            }
            for reference in sorted(
                graph.references.values(),
                key=lambda item: item.id,
            )
        ],
    }

    # UTF-8 保留 RFC 中的原始字符，缩进输出便于人工检查和版本比较。
    output_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def write_graph_dot(
    graph: DocumentGraph,
    output_path: Path,
    *,
    section_selector: str | None = None,
) -> None:
    """将完整图或指定 Section 子树写成 Graphviz DOT。"""

    # DOT 与 JSON 使用相同的输出路径约束，避免两个出口产生不一致行为。
    _validate_output_path(output_path)

    # Section 过滤包含目标 Section 的完整子树；未过滤时包含图中的全部节点。
    included_sections = _select_sections(graph, section_selector)
    included_section_ids = {section.id for section in included_sections}
    included_blocks = [
        block
        for block in graph.blocks.values()
        if block.section_id in included_section_ids
    ]
    included_block_ids = {block.id for block in included_blocks}

    # 先创建主图节点；BCP14 anchor 作为 Block 标签而不是独立图节点。
    anchors_by_block: dict[str, list[str]] = defaultdict(list)
    for anchor in graph.anchors.values():
        anchors_by_block[anchor.block_id].append(anchor.keyword.value)

    lines = [
        "digraph DocumentGraph {",
        '  graph [rankdir="LR", bgcolor="white", nodesep="0.35", ranksep="0.8"];',
        '  node [fontname="Helvetica", fontsize="10"];',
        '  edge [fontname="Helvetica", fontsize="8"];',
    ]

    # 完整图展示 Document 节点；局部 Section 图从选定章节开始，减少无关元素。
    if section_selector is None:
        for document in sorted(graph.documents.values(), key=lambda item: item.id):
            label = f"{document.id}\n{document.title or ''}".rstrip()
            lines.append(_dot_node(document.id, label, "folder", "#dbeafe"))

    # 记录已声明的节点，防止跨范围引用再次声明已有的 Document/Section/Block。
    defined_node_ids = included_section_ids | included_block_ids
    if section_selector is None:
        defined_node_ids |= set(graph.documents)

    # Section 和 Block 使用不同形状与颜色，方便快速辨认图的结构层级。
    for section in included_sections:
        label = f"Section {section.number or '?'}\n{section.title}"
        lines.append(_dot_node(section.id, label, "box", "#e8f3fa"))
    for block in sorted(included_blocks, key=_block_sort_key):
        keywords = ", ".join(anchors_by_block.get(block.id, []))
        suffix = f"\nBCP14: {keywords}" if keywords else ""
        label = f"{block.kind.value} {block.position}\n{_preview(block.text)}{suffix}"
        lines.append(_dot_node(block.id, label, "note", "#ffffff"))

    # Section 的父外键和 Block.section_id 确定性导出全部 CONTAINS 边。
    for section in included_sections:
        parent_id = section.parent_section_id
        if parent_id in included_section_ids:
            lines.append(_dot_edge(parent_id, section.id, "CONTAINS", "#78909c"))
        elif section_selector is None and section.document_id in graph.documents:
            lines.append(
                _dot_edge(
                    section.document_id,
                    section.id,
                    "CONTAINS",
                    "#78909c",
                )
            )
    for block in sorted(included_blocks, key=_block_sort_key):
        lines.append(_dot_edge(block.section_id, block.id, "CONTAINS", "#b0bec5"))

    # 同一 Section 内按 position 排序，相邻 Block 之间导出可派生的 NEXT 边。
    blocks_by_section: dict[str, list[Block]] = defaultdict(list)
    for block in included_blocks:
        blocks_by_section[block.section_id].append(block)
    for blocks in blocks_by_section.values():
        blocks.sort(key=lambda item: item.position)
        for source, target in zip(blocks, blocks[1:]):
            lines.append(
                _dot_edge(
                    source.id,
                    target.id,
                    "NEXT",
                    "#90a4ae",
                    style="dashed",
                )
            )

    # 只导出已确定目标的 REFERENCES；局部图外目标以灰色上下文节点补入。
    for reference in sorted(graph.references.values(), key=lambda item: item.id):
        target_id = reference.resolved_target_id
        if reference.source_block_id not in included_block_ids or target_id is None:
            continue
        if target_id not in defined_node_ids:
            lines.append(
                _dot_node(target_id, _target_label(graph, target_id), "box", "#f3f4f6")
            )
            defined_node_ids.add(target_id)
        lines.append(
            _dot_edge(
                reference.source_block_id,
                target_id,
                "REFERENCES",
                "#a23b72",
                style="bold",
            )
        )

    # 闭合 DOT 文档并保留末尾换行，方便命令行工具和版本控制处理。
    lines.append("}")
    output_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _select_sections(
    graph: DocumentGraph,
    selector: str | None,
) -> list[Section]:
    """返回完整 Section 集合，或解析 selector 后返回其子树。"""

    # 无 selector 时保留解析器插入顺序，即 RFC 的深度优先文档顺序。
    if selector is None:
        return list(graph.sections.values())

    # 支持完整 ID、RFCXML anchor、章节号和带 section- 前缀的简写。
    normalized = selector.removeprefix("section-")
    matches = [
        section
        for section in graph.sections.values()
        if selector in {section.id, section.anchor, section.number}
        or normalized == section.number
        or section.id.endswith(f":section-{normalized}")
    ]
    if not matches:
        raise ValueError(f"unknown section selector: {selector}")
    if len(matches) > 1:
        raise ValueError(f"ambiguous section selector: {selector}")

    # 从唯一目标开始沿 parent_section_id 的反向索引收集所有后代。
    children_by_parent: dict[str, list[Section]] = defaultdict(list)
    for section in graph.sections.values():
        if section.parent_section_id is not None:
            children_by_parent[section.parent_section_id].append(section)

    selected: list[Section] = []
    queue = [matches[0]]
    while queue:
        section = queue.pop(0)
        selected.append(section)
        queue[0:0] = sorted(
            children_by_parent.get(section.id, []),
            key=lambda item: item.order,
        )
    return selected


def _target_label(graph: DocumentGraph, target_id: str) -> str:
    """为局部 DOT 图之外的引用目标生成简短标签。"""

    # 按规范化节点类型查找目标；未知 ID 仍原样显示以保留引用信息。
    if target_id in graph.documents:
        document = graph.documents[target_id]
        return f"{document.id}\n{document.title or ''}".rstrip()
    if target_id in graph.sections:
        section = graph.sections[target_id]
        return f"Section {section.number or '?'}\n{section.title}"
    if target_id in graph.blocks:
        block = graph.blocks[target_id]
        return f"{block.kind.value} {block.position}\n{_preview(block.text)}"
    return target_id


def _dot_node(node_id: str, label: str, shape: str, fill: str) -> str:
    """生成一行经过安全转义的 DOT 节点。"""

    # json.dumps 的双引号与转义规则兼容 DOT quoted string。
    return (
        f"  {json.dumps(node_id)} "
        f"[label={json.dumps(label)}, shape={json.dumps(shape)}, "
        f"style=\"filled\", fillcolor={json.dumps(fill)}];"
    )


def _dot_edge(
    source_id: str,
    target_id: str,
    label: str,
    color: str,
    *,
    style: str = "solid",
) -> str:
    """生成一行带类型标签的 DOT 有向边。"""

    # 所有动态值统一按 quoted string 输出，防止 RFC 文本破坏 DOT 语法。
    return (
        f"  {json.dumps(source_id)} -> {json.dumps(target_id)} "
        f"[label={json.dumps(label)}, color={json.dumps(color)}, "
        f"style={json.dumps(style)}];"
    )


def _preview(text: str, limit: int = 72) -> str:
    """压缩 DOT 节点中的 Block 文本，避免单个节点过宽。"""

    # artwork/sourcecode 的换行统一为空格，超长文本使用省略号截断。
    normalized = " ".join(text.split())
    if len(normalized) <= limit:
        return normalized
    return normalized[: limit - 3] + "..."


def _block_sort_key(block: Block) -> tuple[str, tuple[int, ...]]:
    """提供稳定的 Section、position 组合排序键。"""

    # Section ID 先分组，position 再恢复该 Section 内的规范化文档顺序。
    return block.section_id, block.position


def _validate_output_path(output_path: Path) -> None:
    """确认导出目标的父目录已经存在。"""

    # 不自动创建父目录，使拼错路径能够尽早、明确地失败。
    if not output_path.parent.is_dir():
        raise ValueError(f"output directory does not exist: {output_path.parent}")
