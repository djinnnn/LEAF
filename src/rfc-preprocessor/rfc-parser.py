"""将 RFCXML 规范化为只包含 Document、Section 和 Block 的文档图。

当前阶段只处理确定性的文档结构、BCP 14 anchor 和显式 xref。
后续 candidate selection 逐个选择 BCP14Anchor，不在解析阶段构造上下文。
"""

from __future__ import annotations

import argparse
import hashlib
import re
import sys
from collections import Counter
from collections.abc import Iterable, Sequence
from pathlib import Path
import xml.etree.ElementTree as ET

from data_models import (
    BCP14Anchor,
    BCP14Keyword,
    Block,
    BlockKind,
    Document,
    DocumentGraph,
    DocumentSourceFormat,
    Reference,
    Section,
)


_SECTION_NUMBER_PATTERN = re.compile(
    r"(?:sect|section)-(.+)",
    flags=re.IGNORECASE,
)

_RFC_TEXT_FILENAME_PATTERN = re.compile(
    r"rfc(\d+)\.txt",
    flags=re.IGNORECASE,
)

# RFC TXT 的旧版标题可只有一个空格，新版通常为两个；只匹配水平空白。
# 行首锚定会排除目录中带缩进的条目；附录子章节使用 A.1 形式。
_RFC_TEXT_SECTION_PATTERN = re.compile(
    r"^(?:(?P<numeric>[1-9]\d*(?:\.\d+)*)|"
    r"Appendix\s+(?P<appendix>[A-Z])|"
    r"(?P<appendix_subsection>[A-Z](?:\.\d+)+))\.[ \t]+"
    r"(?P<title>\S.*)$"
)

# RFC TXT 每页重复的页眉和页脚不属于章节语义，生成 Block 前将其删除。
_RFC_TEXT_PAGE_HEADER_PATTERN = re.compile(
    r"^RFC\s+\d+\s+.*\s+"
    r"(?:January|February|March|April|May|June|July|August|September|"
    r"October|November|December)\s+\d{4}\s*$"
)
_RFC_TEXT_PAGE_FOOTER_PATTERN = re.compile(r"^.*\[Page\s+\d+\]\s*$")

_NESTED_BLOCK_TAGS = {
    "ul",
    "ol",
    "dl",
    "table",
    "figure",
    "artwork",
    "sourcecode",
}

# id2xml 转换的旧 RFCXML 会把规范词保留为普通文本。多词规范词必须排在
# 单词规范词之前，避免把 ``MUST NOT`` 错拆成一个 ``MUST`` Anchor。
_BCP14_TEXT_PATTERN = re.compile(
    r"(?<![A-Z])(?:"
    + "|".join(
        re.escape(keyword.value.replace("_", " "))
        for keyword in sorted(
            BCP14Keyword,
            key=lambda item: len(item.value),
            reverse=True,
        )
    )
    + r")(?![A-Z])"
)


def parse_rfc_files(xml_paths: Iterable[Path]) -> DocumentGraph:
    """解析多份本地 RFCXML，并合并为一个 DocumentGraph。"""

    graph = DocumentGraph()
    for xml_path in xml_paths:
        _DocumentScanner(xml_path, graph).scan()
    return graph


def parse_rfc_file(xml_path: Path) -> DocumentGraph:
    """解析一份 RFCXML，或恢复 RFC TXT 中可确定识别的章节结构。"""

    # TXT fallback 与 RFCXML 扫描分离，避免改变正常 XML 解析路径。
    if xml_path.suffix.casefold() == ".txt":
        return _parse_rfc_text_file(xml_path)

    return parse_rfc_files([xml_path])


def _parse_rfc_text_file(text_path: Path) -> DocumentGraph:
    """保存完整 RFC TXT，并恢复格式明确的 Section 及其正文 Block。"""

    # reference 缓存使用稳定的 rfc<number>.txt 文件名，以此确定 Document ID。
    resolved_path = text_path.resolve()
    match = _RFC_TEXT_FILENAME_PATTERN.fullmatch(resolved_path.name)
    if match is None:
        raise ValueError(f"RFC text filename must be rfc<number>.txt: {resolved_path}")

    # 官方 RFC 文本按 UTF-8 读取；原始字节哈希用于实验 provenance。
    data = resolved_path.read_bytes()
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValueError(f"RFC text is not UTF-8: {resolved_path}") from error

    # 完整文本始终保留在 Document 上，Section fallback 不会取代原始来源。
    document_id = f"RFC{match.group(1)}"
    graph = DocumentGraph()
    graph.documents[document_id] = Document(
        id=document_id,
        source_path=resolved_path,
        source_format=DocumentSourceFormat.TEXT,
        sha256=hashlib.sha256(data).hexdigest(),
        text=text,
    )

    # 只接受 RFC TXT 的标准章节标题格式；无法匹配时仍返回全文 Document。
    lines = text.splitlines()
    headings = [
        (line_index, heading_match)
        for line_index, line in enumerate(lines)
        if (heading_match := _RFC_TEXT_SECTION_PATTERN.fullmatch(line))
    ]
    section_ids_by_number: dict[str, str] = {}
    section_orders: Counter[str | None] = Counter()

    for heading_index, (line_index, heading_match) in enumerate(headings):
        number = _rfc_text_section_number(heading_match)
        section_id = _rfc_text_section_id(document_id, number)
        parent_number = number.rpartition(".")[0] or None
        parent_section_id = (
            section_ids_by_number.get(parent_number)
            if parent_number is not None
            else None
        )

        # order 只在同一父章节内递增，与 RFCXML Section 的语义保持一致。
        section_orders[parent_section_id] += 1
        graph.sections[section_id] = Section(
            id=section_id,
            document_id=document_id,
            title=heading_match.group("title").strip(),
            order=section_orders[parent_section_id],
            parent_section_id=parent_section_id,
            number=number,
        )
        section_ids_by_number[number] = section_id

        # 一个 TXT 章节正文保留为一个 Block；子章节从下一标题起另行建模。
        next_line_index = (
            headings[heading_index + 1][0]
            if heading_index + 1 < len(headings)
            else len(lines)
        )
        body = _clean_rfc_text_section_body(lines[line_index + 1 : next_line_index])
        if body:
            block_id = f"{section_id}-1"
            graph.blocks[block_id] = Block(
                id=block_id,
                document_id=document_id,
                section_id=section_id,
                kind=BlockKind.PARAGRAPH,
                text=body,
                position=(1,),
            )

    return graph


def _rfc_text_section_number(heading_match: re.Match[str]) -> str:
    """把普通章节、附录和附录子章节统一成可检索的编号。"""

    # 三个编号分支互斥，因此按优先顺序选择首个非空捕获值。
    return (
        heading_match.group("numeric")
        or heading_match.group("appendix")
        or heading_match.group("appendix_subsection")
    )


def _rfc_text_section_id(document_id: str, number: str) -> str:
    """生成与 RFCXML 章节约定兼容的稳定 Section ID。"""

    # 附录使用 appendix 前缀，数字章节继续使用 section-<number>。
    suffix = f"appendix.{number.casefold()}" if number[0].isalpha() else number
    return f"{document_id}:section-{suffix}"


def _clean_rfc_text_section_body(lines: Sequence[str]) -> str:
    """删除 TXT 分页噪声并将一节正文规范化为检索文本。"""

    # form feed、重复页眉和带 [Page N] 的页脚都不携带章节语义。
    semantic_lines = [
        line.replace("\f", "")
        for line in lines
        if not _RFC_TEXT_PAGE_HEADER_PATTERN.fullmatch(line)
        and not _RFC_TEXT_PAGE_FOOTER_PATTERN.fullmatch(line)
    ]
    return _normalize_text("\n".join(semantic_lines))


class _DocumentScanner:
    """把一份 RFCXML 扫描进共享 DocumentGraph。"""

    def __init__(self, xml_path: Path, graph: DocumentGraph) -> None:
        self.xml_path = xml_path.resolve()
        self.graph = graph
        self.document_id = ""
        self._block_by_element: dict[ET.Element, str] = {}
        self._next_anchor: Counter[str] = Counter()
        self._next_reference: Counter[str] = Counter()
        self._anchor_search_start: Counter[str] = Counter()

    def scan(self) -> None:
        data = self.xml_path.read_bytes()
        try:
            root = ET.fromstring(data)
        except ET.ParseError as error:
            raise ValueError(f"cannot parse RFCXML {self.xml_path}: {error}") from error

        number = root.attrib.get("number", "").strip()
        if not number.isdigit():
            raise ValueError(f"RFCXML has no numeric rfc/@number: {self.xml_path}")

        self.document_id = f"RFC{number}"
        if self.document_id in self.graph.documents:
            raise ValueError(f"duplicate document ID: {self.document_id}")

        front = _child(root, "front")
        title_element = _child(front, "title") if front is not None else None
        title = _extract_text(title_element) if title_element is not None else None
        self.graph.documents[self.document_id] = Document(
            id=self.document_id,
            source_path=self.xml_path,
            source_format=DocumentSourceFormat.RFCXML,
            title=title or None,
            sha256=hashlib.sha256(data).hexdigest(),
        )

        middle = _child(root, "middle")
        if middle is None:
            raise ValueError(f"RFCXML has no middle element: {self.xml_path}")

        top_level_sections: list[ET.Element] = []
        for child in middle:
            if _tag(child) != "section":
                self._report_unsupported(child, self.document_id)
                continue
            top_level_sections.append(child)

        back = _child(root, "back")
        if back is not None:
            top_level_sections.extend(
                child
                for child in back
                if _tag(child) == "section"
                and child.attrib.get("numbered") == "true"
            )

        for section_order, child in enumerate(top_level_sections, start=1):
            self._scan_section(
                child,
                parent_section_id=None,
                order=section_order,
                section_path=(section_order,),
            )

        self._collect_annotations(root)
        self._collect_plain_text_anchors()

    def _scan_section(
        self,
        element: ET.Element,
        *,
        parent_section_id: str | None,
        order: int,
        section_path: tuple[int, ...],
    ) -> None:
        section_id, number = self._section_identity(element, section_path)
        if section_id in self.graph.sections:
            raise ValueError(f"duplicate section ID: {section_id}")

        name = _child(element, "name")
        self.graph.sections[section_id] = Section(
            id=section_id,
            document_id=self.document_id,
            title=_extract_text(name) if name is not None else "",
            order=order,
            parent_section_id=parent_section_id,
            number=number,
            anchor=_optional_attribute(element, "anchor"),
        )

        # name 不属于正文内容，不占 position；其他直属结构都占一个位置槽。
        # subsection 和 unsupported 元素即使不生成父 section 的 Block，也会
        # 消耗槽位，防止以后增加支持时改变后续 Block 的 fallback ID。
        content_slot = 0
        subsection_order = 0
        for child in element:
            tag = _tag(child)
            if tag == "name":
                continue

            content_slot += 1
            position = (content_slot,)

            if tag == "section":
                subsection_order += 1
                self._scan_section(
                    child,
                    parent_section_id=section_id,
                    order=subsection_order,
                    section_path=section_path + (subsection_order,),
                )
            elif tag == "t":
                self._add_block(
                    section_id,
                    child,
                    BlockKind.PARAGRAPH,
                    position,
                    _extract_text(child),
                )
            elif tag in {"ul", "ol"}:
                self._scan_list(child, section_id, position)
            elif tag == "dl":
                self._scan_definition_list(child, section_id, position)
            elif tag == "table":
                self._add_block(
                    section_id,
                    child,
                    BlockKind.TABLE,
                    position,
                    _render_table(child),
                )
            elif tag == "figure":
                self._add_block(
                    section_id,
                    child,
                    BlockKind.ARTWORK,
                    position,
                    _render_figure(child),
                )
            elif tag == "artwork":
                self._add_block(
                    section_id,
                    child,
                    BlockKind.ARTWORK,
                    position,
                    _preserve_text(child),
                )
            elif tag == "sourcecode":
                self._add_block(
                    section_id,
                    child,
                    BlockKind.SOURCECODE,
                    position,
                    _preserve_text(child),
                )
            else:
                self._report_unsupported(child, section_id)

    def _scan_list(
        self,
        element: ET.Element,
        section_id: str,
        container_position: tuple[int, ...],
    ) -> None:
        group_id = self._structural_group_id(
            element,
            section_id,
            "list",
            container_position,
        )

        item_order = 0
        for child in element:
            if _tag(child) != "li":
                self._report_unsupported(child, group_id)
                continue

            item_order += 1
            item_position = container_position + (item_order,)
            text = _extract_list_item_text(child)
            if text:
                self._add_block(
                    section_id,
                    child,
                    BlockKind.LIST_ITEM,
                    item_position,
                    text,
                    structural_group_id=group_id,
                    fallback_source=_single_text_child(child),
                )

            # list item 本身是 Block；其内部嵌套的块级容器继续扩展 position。
            nested_slot = 0
            for nested in child:
                nested_tag = _tag(nested)
                if nested_tag not in _NESTED_BLOCK_TAGS:
                    continue
                if nested_tag == "dl" and _is_layout_continuation(nested):
                    continue

                nested_slot += 1
                nested_position = item_position + (nested_slot,)
                self._scan_nested_block(
                    nested,
                    section_id,
                    nested_position,
                )

    def _scan_nested_block(
        self,
        element: ET.Element,
        section_id: str,
        position: tuple[int, ...],
    ) -> None:
        tag = _tag(element)
        if tag in {"ul", "ol"}:
            self._scan_list(element, section_id, position)
        elif tag == "dl":
            self._scan_definition_list(element, section_id, position)
        elif tag == "table":
            self._add_block(
                section_id,
                element,
                BlockKind.TABLE,
                position,
                _render_table(element),
            )
        elif tag == "figure":
            self._add_block(
                section_id,
                element,
                BlockKind.ARTWORK,
                position,
                _render_figure(element),
            )
        elif tag == "artwork":
            self._add_block(
                section_id,
                element,
                BlockKind.ARTWORK,
                position,
                _preserve_text(element),
            )
        elif tag == "sourcecode":
            self._add_block(
                section_id,
                element,
                BlockKind.SOURCECODE,
                position,
                _preserve_text(element),
            )

    def _scan_definition_list(
        self,
        element: ET.Element,
        section_id: str,
        container_position: tuple[int, ...],
    ) -> None:
        group_id = self._structural_group_id(
            element,
            section_id,
            "definition-list",
            container_position,
        )
        term: ET.Element | None = None
        bodies: list[ET.Element] = []
        definition_order = 0

        def flush_definition() -> None:
            nonlocal term, bodies, definition_order
            if term is None:
                return

            definition_order += 1
            text_parts = [_extract_text(term)]
            text_parts.extend(_extract_text(body) for body in bodies)
            text = "\n".join(part for part in text_parts if part)

            # term 和全部 body 合并为一个 Block。若 body 有 pn/anchor，优先
            # 使用第一个 body 作为 XML provenance，因为规范性正文通常在 dd。
            source = bodies[0] if bodies else term
            self._add_block(
                section_id,
                source,
                BlockKind.DEFINITION,
                container_position + (definition_order,),
                text,
                structural_group_id=group_id,
                fallback_source=term,
                owned_sources=tuple(bodies[1:]),
            )
            term = None
            bodies = []

        for child in element:
            tag = _tag(child)
            if tag == "dt":
                flush_definition()
                term = child
            elif tag == "dd":
                if term is None:
                    self._report_unsupported(
                        child,
                        group_id,
                        "definition body has no preceding term",
                    )
                else:
                    bodies.append(child)
            else:
                self._report_unsupported(child, group_id)

        flush_definition()

    def _add_block(
        self,
        section_id: str,
        source: ET.Element,
        kind: BlockKind,
        position: tuple[int, ...],
        text: str,
        *,
        structural_group_id: str | None = None,
        fallback_source: ET.Element | None = None,
        owned_sources: tuple[ET.Element, ...] = (),
    ) -> None:
        if not text:
            # id2xml 生成的旧 RFCXML 中可能存在只含排版空白的 <t>。
            # 它已经在父 section 中消耗 position 槽，但没有内容可生成 Block。
            return

        xml_pn = _optional_attribute(source, "pn")
        xml_anchor = _optional_attribute(source, "anchor")
        if fallback_source is not None:
            xml_pn = xml_pn or _optional_attribute(fallback_source, "pn")
            xml_anchor = xml_anchor or _optional_attribute(fallback_source, "anchor")

        if xml_pn is not None:
            block_id = f"{self.document_id}:{xml_pn}"
        else:
            block_id = f"{section_id}:block-{_format_position(position)}"

        if block_id in self.graph.blocks:
            raise ValueError(f"duplicate block ID: {block_id}")
        if any(
            block.section_id == section_id and block.position == position
            for block in self.graph.blocks.values()
        ):
            raise ValueError(
                f"duplicate block position in {section_id}: {position}"
            )

        self.graph.blocks[block_id] = Block(
            id=block_id,
            document_id=self.document_id,
            section_id=section_id,
            kind=kind,
            text=text,
            position=position,
            xml_pn=xml_pn,
            xml_anchor=xml_anchor,
            structural_group_id=structural_group_id,
        )
        self._block_by_element[source] = block_id
        if fallback_source is not None:
            self._block_by_element[fallback_source] = block_id
        for owned_source in owned_sources:
            self._block_by_element[owned_source] = block_id

    def _collect_annotations(self, root: ET.Element) -> None:
        """把 bcp14 和 xref 归属到最近的已规范化 Block。"""

        parents = {
            child: parent
            for parent in root.iter()
            for child in parent
        }
        for element in root.iter():
            tag = _tag(element)
            if tag not in {"bcp14", "xref"}:
                continue

            owner: ET.Element | None = element
            while owner is not None and owner not in self._block_by_element:
                owner = parents.get(owner)
            if owner is None:
                continue

            block_id = self._block_by_element[owner]
            if tag == "bcp14":
                self._add_anchor(element, block_id)
            else:
                self._add_reference(element, block_id)

    def _collect_plain_text_anchors(self) -> None:
        """为没有 ``bcp14`` 标签的旧 RFCXML 恢复规范词 Anchor。"""

        # 现代 RFCXML 继续完全信任显式 bcp14 标记；回退扫描只服务于
        # id2xml 等转换工具生成的全纯文本旧文档，避免改变已有 RFC9250 图。
        has_explicit_anchors = any(
            self.graph.blocks[anchor.block_id].document_id == self.document_id
            for anchor in self.graph.anchors.values()
        )
        if has_explicit_anchors:
            return

        document_blocks = [
            block
            for block in self.graph.blocks.values()
            if block.document_id == self.document_id
        ]
        boilerplate_blocks = [
            block
            for block in document_blocks
            if _is_normative_keyword_boilerplate(block.text)
        ]
        if not boilerplate_blocks:
            return

        # boilerplate 中列举的关键词只是定义，不是独立规范要求，因此不为
        # 该 Block 建 Anchor；其余全大写匹配按文本偏移顺序稳定编号。
        boilerplate_ids = {block.id for block in boilerplate_blocks}
        for block in document_blocks:
            if block.id in boilerplate_ids:
                continue
            for match in _BCP14_TEXT_PATTERN.finditer(block.text):
                keyword_text = match.group(0)
                keyword = BCP14Keyword(keyword_text.replace(" ", "_"))
                self._next_anchor[block.id] += 1
                anchor_id = f"{block.id}:A{self._next_anchor[block.id]}"
                self.graph.anchors[anchor_id] = BCP14Anchor(
                    id=anchor_id,
                    block_id=block.id,
                    keyword=keyword,
                    start_offset=match.start(),
                    end_offset=match.end(),
                )

    def _add_anchor(self, element: ET.Element, block_id: str) -> None:
        keyword_text = _normalize_text("".join(element.itertext())).upper()
        try:
            keyword = BCP14Keyword(keyword_text.replace(" ", "_"))
        except ValueError:
            self._report_unsupported(
                element,
                block_id,
                f"unknown BCP14 keyword {keyword_text!r}",
            )
            return

        block = self.graph.blocks[block_id]
        start = block.text.find(keyword_text, self._anchor_search_start[block_id])
        if start < 0:
            start = block.text.find(keyword_text)
        end = start + len(keyword_text) if start >= 0 else None
        if end is not None:
            self._anchor_search_start[block_id] = end

        self._next_anchor[block_id] += 1
        anchor_id = f"{block_id}:A{self._next_anchor[block_id]}"
        self.graph.anchors[anchor_id] = BCP14Anchor(
            id=anchor_id,
            block_id=block_id,
            keyword=keyword,
            start_offset=start if start >= 0 else None,
            end_offset=end,
        )

    def _add_reference(self, xref: ET.Element, block_id: str) -> None:
        target = xref.attrib.get("target", "").strip()
        if not target:
            self._report_unsupported(xref, block_id, "xref has no target")
            return

        self._next_reference[block_id] += 1
        reference_id = f"{block_id}:R{self._next_reference[block_id]}"
        # 与正文共用显示规则，外部章节号不能只留在 target_section 中。
        display_text = _extract_text(xref)
        self.graph.references[reference_id] = Reference(
            id=reference_id,
            source_block_id=block_id,
            raw_target=target,
            target_section=_optional_attribute(xref, "section"),
            display_text=display_text,
        )

    def _section_identity(
        self,
        element: ET.Element,
        section_path: tuple[int, ...],
    ) -> tuple[str, str | None]:
        pn = _optional_attribute(element, "pn")
        anchor = _optional_attribute(element, "anchor")
        number = _section_number(pn) or _section_number(anchor)

        if pn is not None:
            return f"{self.document_id}:{pn}", number
        if number is not None:
            return f"{self.document_id}:section-{number}", number
        if anchor is not None:
            return f"{self.document_id}:section:{anchor}", None
        return (
            f"{self.document_id}:section-path-{_format_position(section_path)}",
            None,
        )

    def _structural_group_id(
        self,
        element: ET.Element,
        section_id: str,
        group_kind: str,
        position: tuple[int, ...],
    ) -> str:
        pn = _optional_attribute(element, "pn")
        anchor = _optional_attribute(element, "anchor")
        if pn is not None:
            return f"{self.document_id}:group:{pn}"
        if anchor is not None:
            return f"{self.document_id}:group:{anchor}"
        return f"{section_id}:{group_kind}-{_format_position(position)}"

    def _report_unsupported(
        self,
        element: ET.Element,
        parent: str,
        reason: str | None = None,
    ) -> None:
        details = f" ({reason})" if reason else ""
        print(
            f"unsupported: <{_tag(element)}> under {parent}{details}",
            file=sys.stderr,
        )


def _extract_list_item_text(element: ET.Element) -> str:
    """提取 list item 自身文本，但不重复包含嵌套块级容器的文本。"""

    parts = [element.text or ""]
    for child in element:
        tag = _tag(child)
        if tag not in _NESTED_BLOCK_TAGS or (
            tag == "dl" and _is_layout_continuation(child)
        ):
            parts.append(_extract_text(child))
        parts.append(child.tail or "")
    # 直接拼接保留 xref 后的标点边界，再统一折叠 XML 中的排版空白。
    return _normalize_text("".join(parts))


def _single_text_child(element: ET.Element) -> ET.Element | None:
    """返回 list item 唯一的 t 子节点，用于补充 pn/anchor provenance。"""

    text_children = [child for child in element if _tag(child) == "t"]
    return text_children[0] if len(text_children) == 1 else None


def _is_layout_continuation(element: ET.Element) -> bool:
    """识别 id2xml 用负 indent 表示的断行续文伪 definition list。

    这种结构不是语义上的术语定义，应合并回所属 list item。正常的 RFCXML
    definition list 使用非负 indent，仍按 term + body 合并为 DEFINITION。
    """

    try:
        return int(element.attrib.get("indent", "0")) < 0
    except ValueError:
        return False


def _render_table(element: ET.Element) -> str:
    """把 table 确定性渲染为便于 LLM 阅读的纯文本。"""

    lines: list[str] = []
    name = _child(element, "name")
    if name is not None:
        title = _extract_text(name)
        if title:
            lines.append(title)

    rows = [nested for nested in element.iter() if _tag(nested) == "tr"]
    for row in rows:
        cells = [
            _extract_text(cell)
            for cell in row
            if _tag(cell) in {"th", "td"}
        ]
        if cells:
            lines.append(" | ".join(cells))

    return "\n".join(lines) if lines else _extract_text(element)


def _render_figure(element: ET.Element) -> str:
    """保留 figure 标题以及 artwork/sourcecode 的换行格式。"""

    parts: list[str] = []
    name = _child(element, "name")
    if name is not None:
        title = _extract_text(name)
        if title:
            parts.append(title)

    for child in element:
        if _tag(child) in {"artwork", "sourcecode"}:
            content = _preserve_text(child)
            if content:
                parts.append(content)
    return "\n".join(parts)


def _render_xref(element: ET.Element, content: str) -> str:
    """还原 RFCXML xref 的可读文字，目标标识仍由 Reference 原样保存。

    sectionFormat 的四种布局遵循 IETF RFCXML vocabulary 的 xref 说明。
    显式内容替代内部引用的显示名称；bare 的显式内容置于章节号之后。
    """
    label = content
    if not label and element.get("format", "default") != "none":
        label = _normalize_text(element.get("derivedContent") or element.get("target") or "")
    section = _optional_attribute(element, "section")
    if section is None:
        return label
    layout = element.get("sectionFormat", "of")
    if layout == "bare":
        return f"{section} ({content})" if content else section
    heading = f"Section {section}"
    if layout not in {"of", "comma", "parens"}:
        raise ValueError(f"unsupported xref sectionFormat: {layout}")
    if not label:
        return heading
    if layout == "of":
        return f"{heading} of {label}"
    if layout == "comma":
        return f"{label}, {heading}"
    return f"{label} ({heading})"


def _extract_text(element: ET.Element) -> str:
    """提取可读文本；xref 的显示文本与外部章节定位一并保留。"""

    parts = [element.text or ""]
    for child in element:
        parts.append(_extract_text(child))
        parts.append(child.tail or "")
    text = _normalize_text("".join(parts))

    # 列表项可能直接传入 xref，故在节点自身统一渲染，而非仅处理子节点。
    if _tag(element) == "xref":
        return _render_xref(element, text)
    return text


def _preserve_text(element: ET.Element) -> str:
    """提取 artwork/sourcecode 文本，同时保留其内部换行和缩进。"""

    return "".join(element.itertext()).strip("\n")


def _section_number(value: str | None) -> str | None:
    if value is None:
        return None
    match = _SECTION_NUMBER_PATTERN.fullmatch(value)
    return match.group(1) if match is not None else None


def _format_position(position: tuple[int, ...]) -> str:
    return ".".join(str(part) for part in position)


def _optional_attribute(element: ET.Element, name: str) -> str | None:
    value = element.attrib.get(name, "").strip()
    return value or None


def _child(element: ET.Element, name: str) -> ET.Element | None:
    for child in element:
        if _tag(child) == name:
            return child
    return None


def _tag(element: ET.Element) -> str:
    return element.tag.rsplit("}", 1)[-1]


def _is_normative_keyword_boilerplate(text: str) -> bool:
    """判断 Block 是否声明 RFC2119/BCP14 全大写规范词语义。"""

    # 旧 RFC2119 模板和新版 BCP14 模板都包含前两个固定片段；最后接受
    # RFC 2119 或 BCP 14 标识，避免在没有规范性声明的普通文档中误扫描。
    normalized = _normalize_text(text).casefold()
    return (
        "the key words" in normalized
        and "are to be interpreted as described in" in normalized
        and ("rfc 2119" in normalized or "bcp 14" in normalized)
    )


def _normalize_text(text: str) -> str:
    return " ".join(text.split())


def _default_corpus_paths() -> list[Path]:
    repository_root = Path(__file__).resolve().parents[2]
    return sorted((repository_root / "corpus" / "rfcxml").rglob("*.xml"))


def _build_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Normalize RFCXML into Document, Section, and Block records."
    )
    parser.add_argument(
        "xml",
        nargs="*",
        type=Path,
        help="RFCXML files; defaults to all XML files under corpus/rfcxml",
    )
    parser.add_argument(
        "--show-blocks",
        action="store_true",
        help="Print every normalized Block after the summary",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_argument_parser().parse_args(argv)
    xml_paths = args.xml or _default_corpus_paths()
    if not xml_paths:
        print("error: no RFCXML files found", file=sys.stderr)
        return 1

    try:
        graph = parse_rfc_files(xml_paths)
    except (OSError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1

    for document_id in graph.documents:
        sections = [
            section
            for section in graph.sections.values()
            if section.document_id == document_id
        ]
        blocks = [
            block
            for block in graph.blocks.values()
            if block.document_id == document_id
        ]
        kinds = Counter(block.kind.value for block in blocks)
        reference_count = sum(
            graph.blocks[reference.source_block_id].document_id == document_id
            for reference in graph.references.values()
        )
        anchor_count = sum(
            graph.blocks[anchor.block_id].document_id == document_id
            for anchor in graph.anchors.values()
        )
        print(
            f"{document_id}: sections={len(sections)} "
            f"blocks={len(blocks)} anchors={anchor_count} "
            f"references={reference_count} "
            f"kinds={dict(sorted(kinds.items()))}"
        )

        if args.show_blocks:
            for block in sorted(
                blocks,
                key=lambda item: (item.section_id, item.position),
            ):
                preview = block.text.replace("\n", " ")
                if len(preview) > 100:
                    preview = preview[:97] + "..."
                print(
                    f"  {block.section_id} {block.position} "
                    f"{block.kind.value} pn={block.xml_pn!r} {preview!r}"
                )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
