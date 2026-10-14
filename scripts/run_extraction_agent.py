#!/usr/bin/env python3
"""对 DocumentGraph 中一个指定 BCP14 Anchor 运行语义提取 Agent。"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
from typing import Sequence


# 源码目录包含连字符，脚本显式加入共享与阶段模块目录。
_PROJECT_ROOT = Path(__file__).resolve().parents[1]
_SHARED_SRC_DIR = _PROJECT_ROOT / "src"
_EXTRACT_AGENT_DIR = _PROJECT_ROOT / "src" / "extract-agent"
_PREPROCESSOR_DIR = _PROJECT_ROOT / "src" / "rfc-preprocessor"
for source_dir in (_SHARED_SRC_DIR, _EXTRACT_AGENT_DIR, _PREPROCESSOR_DIR):
    if str(source_dir) not in sys.path:
        sys.path.insert(0, str(source_dir))


from extraction_agent import (  # noqa: E402
    ExtractionAgent,
    ExtractionAgentError,
)
from graph_loader import load_graph_json  # noqa: E402
from llm_backend import (  # noqa: E402
    LLMBackendError,
    load_llm_backend,
)
from retrieval_tools import GraphRetriever  # noqa: E402


def run_anchor_extraction(
    graph_json_path: Path,
    anchor_id: str,
    config_path: Path,
    *,
    provider: str | None,
    max_rounds: int,
) -> str:
    """加载图与 backend，并返回一个 Anchor 的最终原始模型输出。"""

    # 输入文件在发起网络请求前检查，避免配置或路径错误消耗模型调用。
    if not graph_json_path.is_file():
        raise ValueError(f"graph JSON does not exist: {graph_json_path}")
    if not config_path.is_file():
        raise ValueError(f"LLM config does not exist: {config_path}")

    # Anchor 必须来自已加载图，脚本不接受临时拼接或猜测的目标结构。
    graph = load_graph_json(graph_json_path)
    anchor = graph.anchors.get(anchor_id)
    if anchor is None:
        raise ValueError(f"anchor is not in graph: {anchor_id}")

    # 每次命令只创建一个 backend 和一个单 Anchor Agent，不执行批量遍历。
    backend = load_llm_backend(config_path, provider=provider)
    agent = ExtractionAgent(
        backend=backend,
        retriever=GraphRetriever(graph),
        max_rounds=max_rounds,
    )
    result = agent.extract(anchor)

    # 运行统计写到 stderr，使 stdout 保持为可重定向的原始最终内容。
    print(
        "extraction completed: "
        f"anchor={anchor.id} "
        f"model={result.model} "
        f"rounds={result.rounds} "
        f"tool_calls={result.tool_call_count}",
        file=sys.stderr,
    )
    return result.content


def _build_argument_parser() -> argparse.ArgumentParser:
    """定义单 Anchor 真实运行脚本的命令行参数。"""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "graph_json",
        type=Path,
        help="rfc-preprocessor 生成的 DocumentGraph JSON",
    )
    parser.add_argument(
        "anchor_id",
        help="图中一个完整的 BCP14 Anchor ID",
    )
    parser.add_argument(
        "--config",
        required=True,
        type=Path,
        help="LLM backend TOML 配置路径",
    )
    parser.add_argument(
        "--provider",
        help="覆盖 TOML 顶层 provider；省略时使用配置默认值",
    )
    parser.add_argument(
        "--max-rounds",
        type=int,
        default=8,
        help="单 Anchor 最大模型响应轮数（默认：8）",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """解析参数，运行一个 Anchor，并把最终内容写到 stdout。"""

    args = _build_argument_parser().parse_args(argv)

    # 已知的本地配置、图数据、Agent 和网络错误统一变成简洁非零退出。
    try:
        content = run_anchor_extraction(
            args.graph_json.resolve(),
            args.anchor_id,
            args.config.resolve(),
            provider=args.provider,
            max_rounds=args.max_rounds,
        )
    except (
        OSError,
        ValueError,
        ExtractionAgentError,
        LLMBackendError,
    ) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1

    print(content)
    return 0


# 导入脚本不会启动模型请求，只有直接执行时才运行命令行入口。
if __name__ == "__main__":
    raise SystemExit(main())
