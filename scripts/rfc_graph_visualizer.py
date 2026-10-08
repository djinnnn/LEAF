"""把 DocumentGraph 渲染成无需外部依赖的结构化 HTML。"""

from __future__ import annotations

from collections import defaultdict
from html import escape
from pathlib import Path

from data_models import BCP14Anchor, Block, DocumentGraph, Reference, Section


def write_graph_html(graph: DocumentGraph, output_path: Path) -> None:
    """将完整 DocumentGraph 写成可在浏览器中直接打开的 HTML 文件。"""

    # 输出目录必须已经存在，避免拼错路径时意外创建多层目录。
    if not output_path.parent.is_dir():
        raise ValueError(f"output directory does not exist: {output_path.parent}")

    # 当前查看入口一次处理一份 RFC；显式拒绝空图或多文档图，避免页面归属含糊。
    if len(graph.documents) != 1:
        raise ValueError(
            "HTML visualization currently requires exactly one document, "
            f"got {len(graph.documents)}"
        )
    document = next(iter(graph.documents.values()))

    # 先建立面向展示的反向索引，保持 DocumentGraph 本身仍是唯一事实来源。
    sections_by_parent: dict[str | None, list[Section]] = defaultdict(list)
    for section in graph.sections.values():
        sections_by_parent[section.parent_section_id].append(section)
    for sections in sections_by_parent.values():
        sections.sort(key=lambda item: item.order)

    blocks_by_section: dict[str, list[Block]] = defaultdict(list)
    for block in graph.blocks.values():
        blocks_by_section[block.section_id].append(block)
    for blocks in blocks_by_section.values():
        blocks.sort(key=lambda item: item.position)

    anchors_by_block: dict[str, list[BCP14Anchor]] = defaultdict(list)
    for anchor in graph.anchors.values():
        anchors_by_block[anchor.block_id].append(anchor)
    for anchors in anchors_by_block.values():
        anchors.sort(
            key=lambda item: (
                item.start_offset if item.start_offset is not None else -1,
                item.id,
            )
        )

    references_by_block: dict[str, list[Reference]] = defaultdict(list)
    for reference in graph.references.values():
        references_by_block[reference.source_block_id].append(reference)

    # Section 的嵌套展示对应 CONTAINS 边，Block 的排序对应可派生的 NEXT 边。
    section_html = "".join(
        _render_section(
            section,
            sections_by_parent,
            blocks_by_section,
            anchors_by_block,
            references_by_block,
        )
        for section in sections_by_parent[None]
    )

    # 图例明确说明页面元素如何映射回图模型，避免把 Anchor 误解为独立节点。
    body = f"""
    <header class="page-header">
      <div>
        <p class="eyebrow">Document node</p>
        <h1>{escape(document.id)} · {escape(document.title or "Untitled RFC")}</h1>
        <p class="summary">
          {len(graph.sections)} sections · {len(graph.blocks)} blocks ·
          {len(graph.anchors)} BCP14 anchors · {len(graph.references)} references
        </p>
      </div>
      <div class="legend" aria-label="Graph legend">
        <span><i class="section-key"></i>Section</span>
        <span><i class="block-key"></i>Block</span>
        <span><mark>MUST</mark>BCP14 anchor</span>
        <span><i class="reference-key">→</i>Reference</span>
      </div>
    </header>
    <main class="document-node" id="{escape(document.id, quote=True)}">
      {section_html}
    </main>
    """

    # CSS 与内容一起写入单文件，复制到其他机器后仍可离线查看。
    page = _html_page(document.title or document.id, body)
    output_path.write_text(page, encoding="utf-8")


def _render_section(
    section: Section,
    sections_by_parent: dict[str | None, list[Section]],
    blocks_by_section: dict[str, list[Block]],
    anchors_by_block: dict[str, list[BCP14Anchor]],
    references_by_block: dict[str, list[Reference]],
) -> str:
    """递归渲染一个 Section 及其直属 Block 和子 Section。"""

    # 先渲染直属 Block，使页面中的纵向顺序与 position 的字典序一致。
    block_html = "".join(
        _render_block(
            block,
            anchors_by_block.get(block.id, []),
            references_by_block.get(block.id, []),
        )
        for block in blocks_by_section.get(section.id, [])
    )

    # 子 Section 递归嵌套在父 Section 内，直接表达 Section→Section CONTAINS。
    child_html = "".join(
        _render_section(
            child,
            sections_by_parent,
            blocks_by_section,
            anchors_by_block,
            references_by_block,
        )
        for child in sections_by_parent.get(section.id, [])
    )

    # details 允许折叠大章节；默认展开，首次打开即可看到完整图结构。
    number = f"Section {section.number}" if section.number else "Section"
    return f"""
    <details class="section-node" id="{escape(section.id, quote=True)}" open>
      <summary>
        <span class="node-type">{escape(number)}</span>
        <strong>{escape(section.title)}</strong>
        <code>{escape(section.id)}</code>
      </summary>
      <div class="contains-edge">
        {block_html}
        {child_html}
      </div>
    </details>
    """


def _render_block(
    block: Block,
    anchors: list[BCP14Anchor],
    references: list[Reference],
) -> str:
    """渲染一个 Block，并把附着的 anchor 与 reference 一起展示。"""

    # Anchor offset 来自规范化后的 Block.text，可安全地直接用于关键词高亮。
    text_html = _highlight_anchors(block.text, anchors)

    # Reference 作为来源 Block 的附着边展示；已解析目标可点击跳转到页面节点。
    reference_html = ""
    if references:
        pills = "".join(_render_reference(reference) for reference in references)
        reference_html = f'<div class="references"><span>REFERENCES</span>{pills}</div>'

    # position 同时暴露层级与顺序，便于将页面结果和解析器输出互相核对。
    return f"""
    <article class="block-node" id="{escape(block.id, quote=True)}">
      <div class="block-meta">
        <span>{escape(block.kind.value)}</span>
        <code>position={escape(str(block.position))}</code>
        <code>{escape(block.id)}</code>
      </div>
      <p>{text_html}</p>
      {reference_html}
    </article>
    """


def _highlight_anchors(text: str, anchors: list[BCP14Anchor]) -> str:
    """根据半开 offset 将 BCP14 anchor 标记为 HTML mark。"""

    # 没有 anchor 时直接转义全文，避免进行无意义的 offset 扫描。
    if not anchors:
        return escape(text)

    # 分段转义而不是先转义全文，确保 offset 仍然对应原始规范化文本。
    parts: list[str] = []
    cursor = 0
    for anchor in anchors:
        start = anchor.start_offset
        end = anchor.end_offset

        # 无 offset、越界或重叠的异常 anchor 不高亮，但也不能丢失原始文本。
        if start is None or end is None or start < cursor or end > len(text):
            continue
        parts.append(escape(text[cursor:start]))
        parts.append(
            f'<mark title="{escape(anchor.id, quote=True)}">'
            f"{escape(text[start:end])}</mark>"
        )
        cursor = end

    # 最后补上末尾未被 anchor 覆盖的文本，保持 Block.text 完整不变。
    parts.append(escape(text[cursor:]))
    return "".join(parts)


def _render_reference(reference: Reference) -> str:
    """把一条 Reference 渲染为状态明确的边标签。"""

    # 已解析目标使用页内链接；缺失外部文档等状态保留为不可点击标签。
    label = reference.display_text or reference.raw_target
    target = reference.resolved_target_id
    status = reference.resolution_status.value
    if target is not None:
        return (
            f'<a class="reference resolved" href="#{escape(target, quote=True)}" '
            f'title="{escape(reference.id, quote=True)}">'
            f"→ {escape(label)} <small>{escape(status)}</small></a>"
        )
    return (
        f'<span class="reference unresolved" '
        f'title="{escape(reference.id, quote=True)}">'
        f"→ {escape(label)} <small>{escape(status)}</small></span>"
    )


def _html_page(title: str, body: str) -> str:
    """包装完整 HTML 页面及其离线样式。"""

    # 样式强调层级、原子 Block 和引用状态，不依赖在线字体或前端库。
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{escape(title)} · DocumentGraph</title>
  <style>
    :root {{
      color-scheme: light;
      --ink: #17202a;
      --muted: #68737d;
      --line: #c9d3dc;
      --section: #235789;
      --section-soft: #edf5fb;
      --block: #ffffff;
      --anchor: #ffe082;
      --reference: #a23b72;
      --surface: #f5f7f9;
    }}
    * {{ box-sizing: border-box; }}
    html {{ scroll-behavior: smooth; }}
    body {{
      margin: 0;
      color: var(--ink);
      background: var(--surface);
      font: 14px/1.55 ui-sans-serif, system-ui, sans-serif;
    }}
    .page-header {{
      position: sticky;
      top: 0;
      z-index: 10;
      display: flex;
      justify-content: space-between;
      gap: 24px;
      padding: 20px 32px;
      border-bottom: 1px solid var(--line);
      background: rgba(255, 255, 255, 0.96);
    }}
    h1, p {{ margin: 0; }}
    h1 {{ font-size: 22px; }}
    .eyebrow, .node-type {{
      color: var(--section);
      font-size: 11px;
      font-weight: 800;
      letter-spacing: .08em;
      text-transform: uppercase;
    }}
    .summary, .block-meta {{ color: var(--muted); }}
    .legend {{ display: flex; flex-wrap: wrap; align-items: center; gap: 14px; }}
    .legend span {{ display: inline-flex; align-items: center; gap: 6px; }}
    .legend i {{ width: 13px; height: 13px; border-radius: 3px; }}
    .section-key {{ background: var(--section); }}
    .block-key {{ border: 1px solid var(--line); background: var(--block); }}
    .reference-key {{ color: var(--reference); font-style: normal; font-weight: 800; }}
    .document-node {{ max-width: 1180px; margin: 24px auto; padding: 0 24px 80px; }}
    .section-node {{
      margin: 12px 0;
      border: 1px solid #abc6db;
      border-radius: 9px;
      background: var(--section-soft);
    }}
    .section-node > summary {{
      display: flex;
      align-items: baseline;
      gap: 12px;
      padding: 11px 14px;
      cursor: pointer;
    }}
    .section-node > summary code {{ margin-left: auto; color: var(--muted); }}
    .contains-edge {{
      margin: 0 12px 12px 24px;
      padding-left: 16px;
      border-left: 2px solid var(--line);
    }}
    .block-node {{
      margin: 9px 0;
      padding: 12px 14px;
      border: 1px solid var(--line);
      border-radius: 7px;
      background: var(--block);
      box-shadow: 0 1px 2px rgba(20, 33, 45, .05);
    }}
    .block-node:target, .section-node:target {{ outline: 3px solid #f4a261; }}
    .block-meta {{ display: flex; flex-wrap: wrap; gap: 10px; margin-bottom: 7px; font-size: 11px; }}
    mark {{ padding: 1px 3px; border-radius: 3px; background: var(--anchor); font-weight: 800; }}
    .references {{ display: flex; flex-wrap: wrap; gap: 7px; margin-top: 10px; }}
    .references > span:first-child {{ color: var(--reference); font-size: 10px; font-weight: 800; }}
    .reference {{
      padding: 2px 7px;
      border-radius: 999px;
      color: var(--reference);
      background: #faedf4;
      text-decoration: none;
    }}
    .reference small {{ color: var(--muted); }}
    .unresolved {{ border: 1px dashed #d8a9c1; }}
    @media (max-width: 760px) {{
      .page-header {{ position: static; flex-direction: column; padding: 16px; }}
      .document-node {{ padding: 0 10px 50px; }}
      .section-node > summary {{ align-items: flex-start; flex-direction: column; }}
      .section-node > summary code {{ margin-left: 0; overflow-wrap: anywhere; }}
      .contains-edge {{ margin-left: 10px; padding-left: 9px; }}
    }}
  </style>
</head>
<body>
{body}
</body>
</html>
"""
