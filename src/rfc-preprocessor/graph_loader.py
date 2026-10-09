"""将 schema v2 JSON 恢复为 DocumentGraph。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable, TypeVar

from data_models import (
    BCP14Anchor,
    BCP14Keyword,
    Block,
    BlockKind,
    Document,
    DocumentGraph,
    DocumentSourceFormat,
    Reference,
    ReferenceResolutionStatus,
    ReferenceTargetKind,
    Section,
)


Record = TypeVar("Record")


def load_graph_json(json_path: Path) -> DocumentGraph:
    """读取 exporter 产生的 schema v2 JSON，并恢复全部数据类型。"""

    # Loader 只恢复已有图快照，不负责下载、重新解析或补全引用。
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("DocumentGraph JSON root must be an object")
    if payload.get("schema_version") != 2:
        raise ValueError(
            "loader requires DocumentGraph JSON schema_version=2, "
            f"got {payload.get('schema_version')!r}"
        )

    # 各类记录显式恢复 Enum、Path 和 tuple，避免普通 json.loads 留下弱类型值。
    documents = _index_by_id(
        (
            Document(
                id=row["id"],
                source_path=Path(row["source_path"]),
                source_format=DocumentSourceFormat(row["source_format"]),
                title=row.get("title"),
                sha256=row.get("sha256"),
                text=row.get("text"),
            )
            for row in _rows(payload, "documents")
        ),
        "documents",
    )
    sections = _index_by_id(
        (
            Section(
                id=row["id"],
                document_id=row["document_id"],
                title=row["title"],
                order=row["order"],
                parent_section_id=row.get("parent_section_id"),
                number=row.get("number"),
                anchor=row.get("anchor"),
            )
            for row in _rows(payload, "sections")
        ),
        "sections",
    )
    blocks = _index_by_id(
        (
            Block(
                id=row["id"],
                document_id=row["document_id"],
                section_id=row["section_id"],
                kind=BlockKind(row["kind"]),
                text=row["text"],
                position=tuple(row["position"]),
                xml_pn=row.get("xml_pn"),
                xml_anchor=row.get("xml_anchor"),
                structural_group_id=row.get("structural_group_id"),
            )
            for row in _rows(payload, "blocks")
        ),
        "blocks",
    )
    anchors = _index_by_id(
        (
            BCP14Anchor(
                id=row["id"],
                block_id=row["block_id"],
                keyword=BCP14Keyword(row["keyword"]),
                start_offset=row.get("start_offset"),
                end_offset=row.get("end_offset"),
            )
            for row in _rows(payload, "anchors")
        ),
        "anchors",
    )
    references = _index_by_id(
        (_load_reference(row) for row in _rows(payload, "references")),
        "references",
    )

    # 恢复后的字典就是图的唯一事实来源，不额外保存重复索引。
    graph = DocumentGraph(
        documents=documents,
        sections=sections,
        blocks=blocks,
        anchors=anchors,
        references=references,
    )
    _validate_relationships(graph)
    return graph


def _load_reference(row: dict[str, Any]) -> Reference:
    """恢复一条 Reference，包括可空的目标类型。"""

    # 未解析引用的 target_kind 可以为 None，其余值必须属于当前枚举。
    target_kind = row.get("target_kind")
    return Reference(
        id=row["id"],
        source_block_id=row["source_block_id"],
        raw_target=row["raw_target"],
        target_section=row.get("target_section"),
        display_text=row.get("display_text"),
        start_offset=row.get("start_offset"),
        end_offset=row.get("end_offset"),
        resolution_status=ReferenceResolutionStatus(row["resolution_status"]),
        target_kind=(
            ReferenceTargetKind(target_kind) if target_kind is not None else None
        ),
        target_document_id=row.get("target_document_id"),
        resolved_target_id=row.get("resolved_target_id"),
    )


def _rows(payload: dict[str, Any], name: str) -> list[dict[str, Any]]:
    """取得一类 JSON 记录，并拒绝缺失或非对象记录。"""

    # 五类顶层数组都是 schema v2 的必需字段。
    rows = payload.get(name)
    if not isinstance(rows, list) or not all(
        isinstance(row, dict) for row in rows
    ):
        raise ValueError(f"{name} must be an array of objects")
    return rows


def _index_by_id(records: Iterable[Record], name: str) -> dict[str, Record]:
    """按记录 ID 建立字典，并拒绝重复 ID。"""

    # exporter 输出数组，DocumentGraph 则要求每类记录以唯一 ID 索引。
    index: dict[str, Record] = {}
    for record in records:
        record_id = getattr(record, "id")
        if record_id in index:
            raise ValueError(f"duplicate {name} ID: {record_id}")
        index[record_id] = record
    return index


def _validate_relationships(graph: DocumentGraph) -> None:
    """检查恢复后图中的必要包含关系和已解析目标。"""

    # Section、Block 和 Anchor 必须能够沿包含关系回到已有 Document。
    for section in graph.sections.values():
        if section.document_id not in graph.documents:
            raise ValueError(f"section document does not exist: {section.id}")
        parent = graph.sections.get(section.parent_section_id or "")
        if section.parent_section_id is not None and parent is None:
            raise ValueError(f"parent section does not exist: {section.id}")
        if parent is not None and parent.document_id != section.document_id:
            raise ValueError(f"parent section document does not match: {section.id}")

    for block in graph.blocks.values():
        section = graph.sections.get(block.section_id)
        if section is None or section.document_id != block.document_id:
            raise ValueError(f"block section does not match document: {block.id}")

    for anchor in graph.anchors.values():
        if anchor.block_id not in graph.blocks:
            raise ValueError(f"anchor block does not exist: {anchor.id}")

    # Reference 来源必须存在；只有已经解析出的目标才要求落在当前图中。
    for reference in graph.references.values():
        if reference.source_block_id not in graph.blocks:
            raise ValueError(f"reference source block does not exist: {reference.id}")
        if reference.resolved_target_id is None:
            continue
        if (
            reference.target_kind is ReferenceTargetKind.DOCUMENT
            and reference.resolved_target_id not in graph.documents
        ):
            raise ValueError(f"reference document target does not exist: {reference.id}")
        if (
            reference.target_kind is ReferenceTargetKind.SECTION
            and reference.resolved_target_id not in graph.sections
        ):
            raise ValueError(f"reference section target does not exist: {reference.id}")
