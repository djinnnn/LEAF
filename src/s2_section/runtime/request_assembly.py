"""从 section 契约组装阶段 Prompt 和工具 Schema。"""

import re


def _contract_sections(path, numbers):
    text = path.read_text(encoding="utf-8")
    headings = list(re.finditer(r"(?m)^## (\d+)\..*$", text))
    sections = {}
    for index, heading in enumerate(headings):
        end = headings[index + 1].start() if index + 1 < len(headings) else len(text)
        sections[int(heading.group(1))] = text[heading.start():end].strip()
    title = text.splitlines()[0]
    return title + "\n\n" + "\n\n".join(sections[number] for number in numbers)


def extraction_prompt(root):
    """原文摘取保留语义规则的权威位置，阶段协议 2–5 节是提取方接口。"""
    contracts = root / "contracts"
    parts = [
        (root / "prompts/semantic_extraction.md").read_text(encoding="utf-8"),
        _contract_sections(contracts / "target_policy.md", (2, 3, 4, 5)),
        (contracts / "ir_semantics.md").read_text(encoding="utf-8"),
        _contract_sections(contracts / "evidence_policy.md", (1, 2, 3, 4, 5)),
        _contract_sections(contracts / "stage_protocol.md", (2, 3, 4, 5)),
    ]
    return "\n\n".join(parts)


def stage_prompt(root, stage):
    if stage == "extraction":
        return extraction_prompt(root)
    filenames = {"context_grounding": "context_grounding", "review": "semantic_review",
                 "repair": "semantic_repair"}
    names = ["target_policy", "evidence_policy", "stage_protocol"]
    if stage != "context_grounding":
        names.insert(1, "ir_semantics")
    files = [root / "prompts" / (filenames[stage] + ".md")]
    files.extend(root / "contracts" / (name + ".md") for name in names)
    return "\n\n".join(path.read_text(encoding="utf-8") for path in files)


def stage_entry_schema(stage_schema, entry_name):
    """原样导出指定消息入口及本地 $ref 的传递依赖。"""
    entry = stage_schema["$defs"][entry_name]
    required = set()

    def visit(node):
        if isinstance(node, dict):
            reference = node.get("$ref")
            if reference is not None:
                if not reference.startswith("#/$defs/"):
                    raise ValueError(f"unsupported stage schema reference: {reference}")
                name = reference.removeprefix("#/$defs/")
                if name not in required:
                    required.add(name)
                    visit(stage_schema["$defs"][name])
            for value in node.values():
                visit(value)
        elif isinstance(node, list):
            for value in node:
                visit(value)

    visit(entry)
    return {
        "$schema": stage_schema["$schema"],
        "$defs": {name: definition for name, definition in stage_schema["$defs"].items()
                  if name in required},
        **entry,
    }
