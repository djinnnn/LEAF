"""从 DocumentGraph 选择基于 BCP 14 anchor 的提取候选。"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
import sys


# 当前源码目录使用连字符，无法作为普通 Python package 导入。
_PREPROCESSOR_DIR = Path(__file__).resolve().parents[1] / "rfc-preprocessor"
if str(_PREPROCESSOR_DIR) not in sys.path:
    sys.path.insert(0, str(_PREPROCESSOR_DIR))

from data_models import BCP14Anchor, DocumentGraph, ExtractionUnit  # noqa: E402


def select_bcp14_candidates(
    graph: DocumentGraph,
    *,
    document_id: str | None = None,
) -> list[ExtractionUnit]:
    """按 Primary Block 聚合 anchor，并过滤标准 BCP 14 解释样板。"""

    anchors_by_block: dict[str, list[BCP14Anchor]] = defaultdict(list)
    for anchor in graph.anchors.values():
        if anchor.block_id not in graph.blocks:
            raise ValueError(f"anchor block does not exist: {anchor.block_id}")
        anchors_by_block[anchor.block_id].append(anchor)

    references_by_block: dict[str, list[str]] = defaultdict(list)
    for reference in graph.references.values():
        references_by_block[reference.source_block_id].append(reference.id)

    candidates: list[ExtractionUnit] = []
    for block in graph.blocks.values():
        anchors = anchors_by_block.get(block.id)
        if not anchors:
            continue
        if document_id is not None and block.document_id != document_id:
            continue
        if _is_bcp14_boilerplate(block.text):
            continue

        candidates.append(
            ExtractionUnit(
                id=f"{block.id}:C1",
                primary_block_id=block.id,
                anchor_ids=tuple(anchor.id for anchor in anchors),
                available_reference_ids=tuple(references_by_block[block.id]),
            )
        )

    return candidates


def _is_bcp14_boilerplate(text: str) -> bool:
    normalized = " ".join(text.split()).casefold()
    if not all(
        fragment in normalized
        for fragment in (
            "the key words",
            "are to be interpreted as described in",
        )
    ):
        return False

    modern = all(
        fragment in normalized
        for fragment in (
            "bcp 14",
            "when, and only when",
            "appear in all capitals",
        )
    )
    return modern or "rfc 2119" in normalized
