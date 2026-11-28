#!/usr/bin/env python3
"""按小节直属正文运行 section 版 S2 提取、取证、复核与修订。"""

import argparse
import hashlib
import json
from pathlib import Path
import sys
import tomllib

ROOT = Path(__file__).resolve().parents[1]
for directory in ("src", "src/retrieval", "src/rfc-preprocessor", "src/requirement-extraction"):
    sys.path.insert(0, str(ROOT / directory))

from checkpoint import _checkpoint
from graph_loader import load_graph_json
from llm_backend import load_llm_backend, load_selected_env
from s2_section.runtime.pipeline import EXTRACTION_FILES, S2_ROOT, make_targets, run_workflow


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("graph", type=Path, help="DocumentGraph JSON 路径")
    parser.add_argument("--document-id", default="RFC9250")
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--all", action="store_true", help="选择含合格 BCP 14 目标的全部小节")
    selection.add_argument("--section-id", action="append", help="选择小节，可重复指定")
    parser.add_argument("--config", type=Path, default=ROOT / "src/llm/llm.toml")
    parser.add_argument("--env-file", type=Path, help="按公共规则读取选定的凭证环境变量")
    parser.add_argument("--output", type=Path, required=True, help="独立运行结果 JSON 路径")
    args = parser.parse_args(argv)

    try:
        graph = load_graph_json(args.graph)
        targets = make_targets(graph, document_id=args.document_id,
                               section_ids=None if args.all else args.section_id)
        if args.env_file:
            config = tomllib.loads(args.config.read_text(encoding="utf-8"))
            load_selected_env(args.env_file, config["providers"][config["provider"]]["api_key_env"])
        backend = load_llm_backend(args.config)
        inputs = (args.graph, args.config, *EXTRACTION_FILES,
                  *(S2_ROOT / "prompts" / filename for filename in
                    ("context_grounding.md", "semantic_review.md", "semantic_repair.md")),
                  S2_ROOT / "contracts/output.schema.json", S2_ROOT / "contracts/stage.schema.json")
        fingerprints = {str(path): hashlib.sha256(path.read_bytes()).hexdigest() for path in inputs}
        result = {
            "stage": "S2", "variant": "section", "document_id": args.document_id,
            "input_sha256": fingerprints, "runs": [],
        }
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8"):
            pass
        _checkpoint(args.output, result)
        for target in targets:
            result["runs"].append({})

            def save(record):
                result["runs"][-1] = record
                _checkpoint(args.output, result)

            record = run_workflow(target, backend=backend, graph=graph, checkpoint=save)
            if record["status"] == "failed":
                break
    except (OSError, ValueError, KeyError) as error:
        print(str(error), file=sys.stderr)
        return 1

    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    return int(any(not run["delivered"] for run in result["runs"]))


if __name__ == "__main__":
    raise SystemExit(main())
