"""确定性解析 DocumentGraph 中已经采集的显式引用。"""

from __future__ import annotations

import re
from collections import Counter, defaultdict, deque
from collections.abc import Callable, Iterable
from dataclasses import replace
from pathlib import Path

from data_models import (
    DocumentGraph,
    Reference,
    ReferenceResolutionStatus,
    ReferenceTargetKind,
)


_RFC_TARGET_PATTERN = re.compile(r"RFC(\d+)", flags=re.IGNORECASE)
Target = tuple[ReferenceTargetKind, str]
FetchDocument = Callable[[str], Path]
ParseDocument = Callable[[Path], DocumentGraph]


def resolve_references(
    graph: DocumentGraph,
) -> Counter[ReferenceResolutionStatus]:
    """就地更新全部 Reference，并返回各解析状态的数量。"""

    targets = _build_target_indexes(graph)
    for reference_id, reference in list(graph.references.items()):
        graph.references[reference_id] = _resolve_reference(
            reference,
            graph,
            targets,
        )
    return Counter(ref.resolution_status for ref in graph.references.values())


def expand_reference_closure(
    graph: DocumentGraph,
    reference_ids: Iterable[str],
    *,
    fetch_document: FetchDocument,
    parse_document: ParseDocument,
    max_depth: int = 2,
    max_documents: int = 20,
) -> set[str]:
    """从指定引用开始，受限地下载、解析并合并外部 RFC 闭包。"""

    if max_depth < 0 or max_documents < 0:
        raise ValueError("max_depth and max_documents must be non-negative")

    resolve_references(graph)
    queue = deque((reference_id, 1) for reference_id in reference_ids)
    loaded: set[str] = set()

    while queue and len(loaded) < max_documents:
        reference_id, depth = queue.popleft()
        reference = graph.references.get(reference_id)
        if reference is None:
            raise ValueError(f"unknown reference ID: {reference_id}")
        if (
            reference.resolution_status
            is not ReferenceResolutionStatus.NEEDS_DOCUMENT
            or reference.target_document_id is None
            or depth > max_depth
        ):
            continue

        document_id = reference.target_document_id
        if document_id not in graph.documents:
            subgraph = parse_document(fetch_document(document_id))
            if document_id not in subgraph.documents:
                raise ValueError(
                    f"parsed graph does not contain requested document {document_id}"
                )
            _merge_graph(graph, subgraph)
            loaded.add(document_id)
            resolve_references(graph)

        if depth < max_depth:
            queue.extend(
                (candidate.id, depth + 1)
                for candidate in graph.references.values()
                if candidate.target_document_id is not None
                and candidate.resolution_status
                is ReferenceResolutionStatus.NEEDS_DOCUMENT
                and graph.blocks[candidate.source_block_id].document_id == document_id
            )

    return loaded


def _resolve_reference(
    reference: Reference,
    graph: DocumentGraph,
    targets: dict[str, dict[str, Target]],
) -> Reference:
    source = graph.blocks.get(reference.source_block_id)
    if source is None:
        raise ValueError(
            f"reference source block does not exist: {reference.source_block_id}"
        )

    local_target = targets[source.document_id].get(reference.raw_target)
    if local_target is not None:
        kind, target_id = local_target
        return replace(
            reference,
            resolution_status=ReferenceResolutionStatus.RESOLVED,
            target_kind=kind,
            target_document_id=source.document_id,
            resolved_target_id=target_id,
        )

    match = _RFC_TARGET_PATTERN.fullmatch(reference.raw_target)
    if match is None:
        return replace(
            reference,
            resolution_status=ReferenceResolutionStatus.UNSUPPORTED_TARGET,
            target_kind=ReferenceTargetKind.EXTERNAL,
        )

    target_document_id = f"RFC{match.group(1)}"
    target_kind = (
        ReferenceTargetKind.SECTION
        if reference.target_section is not None
        else ReferenceTargetKind.DOCUMENT
    )
    if target_document_id not in graph.documents:
        return replace(
            reference,
            resolution_status=ReferenceResolutionStatus.NEEDS_DOCUMENT,
            target_kind=target_kind,
            target_document_id=target_document_id,
        )

    if reference.target_section is None:
        return replace(
            reference,
            resolution_status=ReferenceResolutionStatus.RESOLVED,
            target_kind=ReferenceTargetKind.DOCUMENT,
            target_document_id=target_document_id,
            resolved_target_id=target_document_id,
        )

    section = reference.target_section.removeprefix("section-")
    target = (
        targets[target_document_id].get(reference.target_section)
        or targets[target_document_id].get(section)
        or targets[target_document_id].get(f"section-{section}")
    )
    if target is None:
        return replace(
            reference,
            resolution_status=ReferenceResolutionStatus.TARGET_NOT_FOUND,
            target_kind=ReferenceTargetKind.SECTION,
            target_document_id=target_document_id,
        )

    kind, target_id = target
    return replace(
        reference,
        resolution_status=ReferenceResolutionStatus.RESOLVED,
        target_kind=kind,
        target_document_id=target_document_id,
        resolved_target_id=target_id,
    )


def _build_target_indexes(
    graph: DocumentGraph,
) -> dict[str, dict[str, Target]]:
    indexes: dict[str, dict[str, Target]] = defaultdict(dict)

    for section in graph.sections.values():
        keys = {
            section.id,
            section.id.split(":", 1)[-1],
            section.anchor,
            section.number,
            f"section-{section.number}" if section.number else None,
        }
        _add_targets(
            indexes[section.document_id],
            keys,
            (ReferenceTargetKind.SECTION, section.id),
        )

    for block in graph.blocks.values():
        # RFCXML 允许 xref 指向 table、figure 或段落 anchor。检索图不暴露
        # Block 级引用目标，而是保留原始 raw_target 并统一定位到所属 Section。
        keys = {
            block.id,
            block.id.split(":", 1)[-1],
            block.xml_pn,
            block.xml_anchor,
        }
        _add_targets(
            indexes[block.document_id],
            keys,
            (ReferenceTargetKind.SECTION, block.section_id),
        )

    return indexes


def _add_targets(
    index: dict[str, Target],
    keys: set[str | None],
    target: Target,
) -> None:
    for key in keys:
        if key is None:
            continue
        existing = index.get(key)
        if existing is not None and existing != target:
            raise ValueError(f"ambiguous RFCXML target {key!r}")
        index[key] = target


def _merge_graph(target: DocumentGraph, source: DocumentGraph) -> None:
    for name in ("documents", "sections", "blocks", "anchors", "references"):
        target_records = getattr(target, name)
        for record_id, record in getattr(source, name).items():
            existing = target_records.get(record_id)
            if existing is not None and existing != record:
                raise ValueError(f"conflicting {name} record: {record_id}")
            target_records[record_id] = record
