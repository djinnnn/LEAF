"""面向 Extraction Agent 的确定性只读 DocumentGraph 检索工具。"""

from __future__ import annotations

from pathlib import Path
import sys
from typing import Any


# 当前源码目录使用连字符，无法作为普通 Python package 导入。
_PREPROCESSOR_DIR = Path(__file__).resolve().parents[1] / "rfc-preprocessor"
if str(_PREPROCESSOR_DIR) not in sys.path:
    sys.path.insert(0, str(_PREPROCESSOR_DIR))

from data_models import (  # noqa: E402
    Block,
    Document,
    DocumentGraph,
    Reference,
    ReferenceResolutionStatus,
    ReferenceTargetKind,
    Section,
)


JsonObject = dict[str, Any]


class GraphRetriever:
    """把 DocumentGraph 暴露为无副作用、JSON 可序列化的查询接口。"""

    def __init__(self, graph: DocumentGraph) -> None:
        """绑定一份已经解析或从 JSON 恢复的 DocumentGraph。"""

        self._graph = graph

    def get_block(self, block_id: str) -> JsonObject:
        """返回指定 Block 的完整文本和结构定位信息。"""

        # 未知 ID 明确报错，防止 Agent 把拼错的 ID 当成空检索结果。
        block = self._graph.blocks.get(block_id)
        if block is None:
            raise ValueError(f"unknown block ID: {block_id}")
        return _block_payload(block)

    def get_neighbors(
        self,
        block_id: str,
        *,
        before: int = 1,
        after: int = 1,
    ) -> JsonObject:
        """返回同一 Section 内按 position 排序的前后 Block。"""

        # 检索窗口必须显式受限，避免负数切片产生含义相反的结果。
        if before < 0 or after < 0:
            raise ValueError("before and after must be non-negative")

        # Block 的邻接关系由所属 Section 和 position 确定性推导。
        block = self._require_block(block_id)
        section_blocks = self._section_blocks(block.section_id)
        block_index = next(
            index
            for index, candidate in enumerate(section_blocks)
            if candidate.id == block_id
        )
        previous = section_blocks[max(0, block_index - before) : block_index]
        following = section_blocks[block_index + 1 : block_index + 1 + after]
        return {
            "target_block_id": block_id,
            "before": [_block_payload(item) for item in previous],
            "after": [_block_payload(item) for item in following],
        }

    def get_section(self, section_id: str) -> JsonObject:
        """返回 Section 元数据、直属 Blocks 和直接子 Section。"""

        # Section 正文只包含直接归属的 Blocks，子章节通过 ID 单独按需读取。
        section = self._graph.sections.get(section_id)
        if section is None:
            raise ValueError(f"unknown section ID: {section_id}")
        child_sections = sorted(
            (
                candidate
                for candidate in self._graph.sections.values()
                if candidate.parent_section_id == section_id
            ),
            key=lambda item: item.order,
        )
        return {
            "section": _section_payload(section),
            "blocks": [
                _block_payload(block)
                for block in self._section_blocks(section_id)
            ],
            "child_sections": [
                _section_payload(child) for child in child_sections
            ],
        }

    def get_structural_group(self, block_id: str) -> JsonObject:
        """返回同组 Blocks，以及结构上嵌套在目标 Block 下的 Blocks。"""

        # 没有 structural_group_id 表示该 Block 不属于可恢复的结构容器。
        block = self._require_block(block_id)
        if block.structural_group_id is None:
            return {
                "source_block_id": block_id,
                "structural_group_id": None,
                "blocks": [],
            }

        # 同组成员提供共享的 list/definition 语境；position 以目标位置为
        # 前缀的更深层 Block 则是目标项直接或间接包含的结构化正文。
        # 两类结果可能重叠，因此以稳定 Block ID 去重后再按文档位置排序。
        position_depth = len(block.position)
        members = sorted(
            {
                candidate.id: candidate
                for candidate in self._graph.blocks.values()
                if candidate.section_id == block.section_id
                and (
                    candidate.structural_group_id == block.structural_group_id
                    or (
                        len(candidate.position) > position_depth
                        and candidate.position[:position_depth] == block.position
                    )
                )
            }.values(),
            key=lambda item: item.position,
        )
        return {
            "source_block_id": block_id,
            "structural_group_id": block.structural_group_id,
            "blocks": [_block_payload(member) for member in members],
        }

    def list_references(self, block_id: str) -> JsonObject:
        """列出 Block 中的引用和目标元数据，但不展开目标正文。"""

        # 先确认来源 Block 存在，使“没有引用”和“Block 不存在”含义不同。
        self._require_block(block_id)
        references = sorted(
            (
                reference
                for reference in self._graph.references.values()
                if reference.source_block_id == block_id
            ),
            key=_reference_sort_key,
        )
        return {
            "source_block_id": block_id,
            "references": [
                self._reference_descriptor(reference)
                for reference in references
            ],
        }

    def read_reference(self, reference_id: str) -> JsonObject:
        """按需读取一条已登记引用的 Section 正文或 Document 导航信息。"""

        # 未解析引用返回结构化的空目标，让 Agent 能看到失败状态而不猜测正文。
        reference = self._graph.references.get(reference_id)
        if reference is None:
            raise ValueError(f"unknown reference ID: {reference_id}")
        descriptor = self._reference_descriptor(reference)
        if (
            reference.resolution_status is not ReferenceResolutionStatus.RESOLVED
            or reference.resolved_target_id is None
        ):
            return {"reference": descriptor, "target": None}

        # Section 引用直接返回该节正文，这是 Agent 可采用的实际上下文。
        if reference.target_kind is ReferenceTargetKind.SECTION:
            return {
                "reference": descriptor,
                "target": self.get_section(reference.resolved_target_id),
            }

        # Document 引用只返回元数据和顶层 Section 入口，绝不一次展开整份 RFC。
        if reference.target_kind is ReferenceTargetKind.DOCUMENT:
            document = self._graph.documents.get(reference.resolved_target_id)
            if document is None:
                raise ValueError(
                    f"reference document target does not exist: {reference_id}"
                )
            top_level_sections = sorted(
                (
                    section
                    for section in self._graph.sections.values()
                    if section.document_id == document.id
                    and section.parent_section_id is None
                ),
                key=lambda item: item.order,
            )
            return {
                "reference": descriptor,
                "target": {
                    "document": _document_payload(document),
                    "top_level_sections": [
                        _section_payload(section)
                        for section in top_level_sections
                    ],
                    "section_content_available": bool(top_level_sections),
                },
            }

        # RESOLVED 状态只允许落在当前模型支持的 Document 或 Section。
        raise ValueError(f"unsupported resolved reference target: {reference_id}")

    def _require_block(self, block_id: str) -> Block:
        """返回已有 Block，供多个公开工具共用一致的错误行为。"""

        block = self._graph.blocks.get(block_id)
        if block is None:
            raise ValueError(f"unknown block ID: {block_id}")
        return block

    def _section_blocks(self, section_id: str) -> list[Block]:
        """按 position 返回直接归属于 Section 的 Blocks。"""

        return sorted(
            (
                block
                for block in self._graph.blocks.values()
                if block.section_id == section_id
            ),
            key=lambda item: item.position,
        )

    def _reference_descriptor(self, reference: Reference) -> JsonObject:
        """生成不包含目标正文的引用描述。"""

        # 标题只用于帮助 LLM 判断是否展开，不改变已解析的目标关系。
        target_title = None
        if reference.resolved_target_id in self._graph.sections:
            target_title = self._graph.sections[reference.resolved_target_id].title
        elif reference.target_document_id in self._graph.documents:
            target_title = self._graph.documents[
                reference.target_document_id
            ].title

        return {
            "id": reference.id,
            "display_text": reference.display_text,
            "raw_target": reference.raw_target,
            "target_section": reference.target_section,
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
            "target_title": target_title,
        }


def _block_payload(block: Block) -> JsonObject:
    """把 Block 转为 Agent 工具可直接序列化的字典。"""

    return {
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


def _section_payload(section: Section) -> JsonObject:
    """把 Section 转为不包含正文的轻量字典。"""

    return {
        "id": section.id,
        "document_id": section.document_id,
        "title": section.title,
        "number": section.number,
        "parent_section_id": section.parent_section_id,
        "order": section.order,
    }


def _document_payload(document: Document) -> JsonObject:
    """返回 Document 元数据，明确排除可能很大的全文字段。"""

    return {
        "id": document.id,
        "title": document.title,
        "source_format": document.source_format.value,
        "has_full_text": document.text is not None,
    }


def _reference_sort_key(reference: Reference) -> tuple[int, int, str]:
    """按原文 offset 排列引用，缺少 offset 时以 ID 保持确定性。"""

    # 当前部分引用没有 offset，此时使用 ID 末尾的 R 序号保持原文顺序。
    offset = reference.start_offset
    suffix = reference.id.rsplit(":R", 1)[-1]
    sequence = int(suffix) if suffix.isdigit() else sys.maxsize
    return (
        offset if offset is not None else sys.maxsize,
        sequence,
        reference.id,
    )
