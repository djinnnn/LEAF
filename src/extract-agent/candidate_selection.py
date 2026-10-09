"""从 DocumentGraph 选择基于 BCP 14 anchor 的提取候选。"""

from __future__ import annotations

from pathlib import Path
import sys


# 当前源码目录使用连字符，无法作为普通 Python package 导入。
_PREPROCESSOR_DIR = Path(__file__).resolve().parents[1] / "rfc-preprocessor"
if str(_PREPROCESSOR_DIR) not in sys.path:
    sys.path.insert(0, str(_PREPROCESSOR_DIR))

from data_models import BCP14Anchor, DocumentGraph  # noqa: E402


def select_bcp14_candidates(
    graph: DocumentGraph,
    *,
    document_id: str | None = None,
) -> list[BCP14Anchor]:
    """逐个返回目标 Document 中可进入提取阶段的 BCP 14 anchor。

    Candidate selection 只确定任务边界，不提前选择结构上下文或展开引用。
    同一个 Block 中的多个 anchor 会成为多个独立任务。
    """

    candidates: list[BCP14Anchor] = []
    for anchor in graph.anchors.values():
        # anchor 必须能够确定性地回到来源 Block，Agent 才能从它开始检索。
        block = graph.blocks.get(anchor.block_id)
        if block is None:
            raise ValueError(f"anchor block does not exist: {anchor.block_id}")
        if document_id is not None and block.document_id != document_id:
            continue
        if _is_bcp14_boilerplate(block.text):
            continue

        # 这里只交付 anchor 本身；所需上下文由 Agent 运行时按需检索。
        candidates.append(anchor)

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
