#!/usr/bin/env python3
"""从 DocumentGraph JSON 查看一个 BCP14 anchor 及其所在 Block。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Sequence


def inspect_anchor(json_path: Path, document_id: str, index: int) -> None:
    """打印目标 Document 中指定序号的 anchor 及其所在 Block。"""

    # 这个脚本只读取预处理产物，不参与图的构建或修改。
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    blocks = {
        block["id"]: block
        for block in payload.get("blocks", [])
    }

    # 外部 RFC 只作为检索上下文；待提取的 anchor 必须属于目标 RFC。
    anchors = [
        anchor
        for anchor in payload.get("anchors", [])
        if anchor["block_id"] in blocks
        and blocks[anchor["block_id"]]["document_id"] == document_id
    ]
    if not 1 <= index <= len(anchors):
        raise ValueError(
            f"anchor index for {document_id} must be between 1 and "
            f"{len(anchors)}, got {index}"
        )

    # “第 23 个”按日常习惯从 1 开始计数，因此对应列表下标 22。
    anchor = anchors[index - 1]
    block = blocks.get(anchor["block_id"])

    # 分开打印 anchor 和来源 Block，便于观察最小任务标识与原文的关系。
    print(f"{document_id} Anchor #{index}")
    print(json.dumps(anchor, ensure_ascii=False, indent=2))
    print("\nSource Block")
    print(json.dumps(block, ensure_ascii=False, indent=2))


def _build_argument_parser() -> argparse.ArgumentParser:
    """定义查看脚本的最小命令行参数。"""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("json_path", type=Path, help="DocumentGraph JSON 路径")
    parser.add_argument(
        "--document-id",
        default="RFC9250",
        help="只查看该 Document 的 anchor（默认：RFC9250）",
    )
    parser.add_argument(
        "--index",
        type=int,
        default=23,
        help="要查看的 anchor 序号，从 1 开始（默认：23）",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """读取命令行参数并打印指定 anchor。"""

    args = _build_argument_parser().parse_args(argv)
    inspect_anchor(args.json_path, args.document_id, args.index)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
