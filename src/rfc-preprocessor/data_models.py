"""RFC 预处理阶段使用的确定性数据结构。

这一层只记录 RFCXML 中可以确定获得的文档结构、BCP 14 锚点和显式引用。
它不判断某段引用是否真的影响语义提取；这类判断留给后续 retrieval agent。

为了避免图结构过度复杂，图中只有 Document、Section 和 Block 三类节点：

* Section 的父子关系表达章节层级；
* Block 是送入后续提取流程的最小原子文本块；
* CONTAINS 和 NEXT 关系由外键与 position 字段确定性推导；
* BCP14Anchor 和 Reference 是附着在 Block 上的记录，不作为图节点。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path


class BlockKind(str, Enum):
    """RFCXML 内容规范化后的 Block 类型。"""
    PARAGRAPH = "paragraph"
    LIST_ITEM = "list_item"
    DEFINITION = "definition"
    TABLE = "table"
    ARTWORK = "artwork"
    SOURCECODE = "sourcecode"


class BCP14Keyword(str, Enum):
    """BCP 14 中定义的规范性关键词，使用下划线统一多词形式。"""

    MUST = "MUST"
    MUST_NOT = "MUST_NOT"
    REQUIRED = "REQUIRED"
    SHALL = "SHALL"
    SHALL_NOT = "SHALL_NOT"
    SHOULD = "SHOULD"
    SHOULD_NOT = "SHOULD_NOT"
    RECOMMENDED = "RECOMMENDED"
    NOT_RECOMMENDED = "NOT_RECOMMENDED"
    MAY = "MAY"
    OPTIONAL = "OPTIONAL"


class ReferenceResolutionStatus(str, Enum):
    """显式引用的确定性解析状态。"""

    UNRESOLVED = "unresolved"
    RESOLVED = "resolved"
    NEEDS_DOCUMENT = "needs_document"
    TARGET_NOT_FOUND = "target_not_found"
    UNSUPPORTED_TARGET = "unsupported_target"


class ReferenceTargetKind(str, Enum):
    """规范化后的引用目标类型；解析前可以保持为 ``None``。

    RFCXML 可以用 anchor 指向 table、figure 或其他 Block，但检索图统一把
    这些目标映射到所属 Section，因此这里不暴露 Block 级引用目标。
    """

    DOCUMENT = "document"
    SECTION = "section"
    EXTERNAL = "external"


class DocumentSourceFormat(str, Enum):
    """Document 的本地来源格式。"""

    RFCXML = "rfcxml"
    TEXT = "text"


@dataclass(frozen=True)
class Document:
    """一份本地 RFC 文档及其来源信息。

    RFCXML 来源的结构内容保存在 Section 和 Block 中，``text`` 为 ``None``。
    无法可靠转换为 RFCXML 的纯文本 RFC 不伪造结构，而是把完整内容保存在
    ``text`` 中，供后续检索工具按 Document 粒度读取。
    """

    id: str
    source_path: Path
    source_format: DocumentSourceFormat
    title: str | None = None
    sha256: str | None = None
    text: str | None = None


@dataclass(frozen=True)
class Section:
    """RFC 的章节节点。

    ``parent_section_id`` 为 ``None`` 时表示顶层章节。章节之间的顺序由
    同一父章节下的 ``order`` 表达。
    """

    id: str
    document_id: str
    title: str
    order: int
    parent_section_id: str | None = None
    number: str | None = None
    anchor: str | None = None


@dataclass(frozen=True)
class Block:
    """经过结构规范化后的最小原子文本块。

    paragraph、list item、definition、table 等内容统一表示为 Block。
    definition term 和 body 合并为一个 DEFINITION Block；``kind`` 保留
    规范化后的结构类别。

    ``position`` 表示 Block 在所属 section 的规范化内容树中的层级位置，
    而不是 XML DOM 的原始 child index。例如：

    * ``(1,)``：第 1 个顶层 Block；
    * ``(2, 1)``：第 2 个顶层结构中的第 1 个子 Block；
    * ``(2, 3, 1)``：第 2 个顶层结构的第 3 个子项中的第 1 个 Block。

    position 的字典序表示文档顺序，共同前缀表示结构层级。因此 Block 的
    NEXT/PREVIOUS 和兄弟关系都可以确定性推导。

    ``structural_group_id`` 标识属于同一个 list、definition list 等结构
    容器的 Block，从而保留原始结构分组，而不必把容器建成图节点。
    ``xml_pn`` 和 ``xml_anchor`` 保存 RFCXML 原始标识，用于引用解析、
    provenance、debugging，以及与原始文档进行稳定映射。
    """

    id: str
    document_id: str
    section_id: str
    kind: BlockKind
    text: str
    position: tuple[int, ...]
    xml_pn: str | None = None
    xml_anchor: str | None = None
    structural_group_id: str | None = None


@dataclass(frozen=True)
class BCP14Anchor:
    """Block 内一次 BCP 14 关键词出现的位置。

    offset 使用规范化后 ``Block.text`` 的半开区间 ``[start, end)``。
    对暂时无法可靠计算 offset 的输入，两个字段都可以为 ``None``。
    """

    id: str
    block_id: str
    keyword: BCP14Keyword
    start_offset: int | None = None
    end_offset: int | None = None


@dataclass(frozen=True)
class Reference:
    """Block 中一次显式 ``<xref>`` 引用。

    ``raw_target`` 和 ``target_section`` 原样保存 RFCXML 属性；解析器只在
    能确定目标时填写 resolved 字段。指向 table、figure 或其他 Block 的
    RFCXML anchor 会规范化到所属 Section。后续 LLM 只能请求展开这些已
    登记的 reference ID，不能自行猜测引用目标。
    """

    id: str
    source_block_id: str
    raw_target: str
    target_section: str | None = None
    display_text: str | None = None
    start_offset: int | None = None
    end_offset: int | None = None
    resolution_status: ReferenceResolutionStatus = (
        ReferenceResolutionStatus.UNRESOLVED
    )
    target_kind: ReferenceTargetKind | None = None
    target_document_id: str | None = None
    resolved_target_id: str | None = None


@dataclass(frozen=True)
class ExtractionUnit:
    """预处理阶段交给语义提取阶段的最小输入边界。

    Primary Block 始终是包含一个或多个 BCP14 anchor 的原子 Block。
    ``structural_context_block_ids`` 只包含恢复列表主语或后置列表所必需的
    最小闭包。显式引用只登记在 ``available_reference_ids`` 中，不在此
    阶段提前展开为文本。

    这里保存 ID 而不复制 Block 文本；真正构造 LLM prompt 时统一从
    DocumentGraph 读取，避免同一来源内容出现多份不一致副本。
    """

    id: str
    primary_block_id: str
    anchor_ids: tuple[str, ...]
    structural_context_block_ids: tuple[str, ...] = ()
    available_reference_ids: tuple[str, ...] = ()


@dataclass
class DocumentGraph:
    """RFC 预处理结果的最小规范化图。

    这些字典保存唯一事实来源。章节包含关系来自 ``parent_section_id``，
    Section→Block 包含关系来自 ``section_id``，Block 的 NEXT/PREVIOUS 来自
    ``position``。面向查询的反向索引应在后续查询层中派生，而不在这里
    重复保存，以减少状态冗余和不一致风险。

    ``REFERENCES`` 边由 Reference 的 ``source_block_id`` 与
    ``resolved_target_id`` 表达。它只是显式引用关系，并不代表该目标一定
    是某个 SemanticUnit 的语义依赖。
    """

    documents: dict[str, Document] = field(default_factory=dict)
    sections: dict[str, Section] = field(default_factory=dict)
    blocks: dict[str, Block] = field(default_factory=dict)
    anchors: dict[str, BCP14Anchor] = field(default_factory=dict)
    references: dict[str, Reference] = field(default_factory=dict)
