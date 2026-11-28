#!/usr/bin/env python3
"""接收 S2 section 结果，生成参数化的 S3 模型及逐目标就绪信息。"""

import argparse
import json
import os
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.s3.s2_input import read_json, read_s2_result


def deliver(value, output):
    if output is None:
        print(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False))
        return
    output.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", dir=output.parent, encoding="utf-8", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.link(temporary, output)  # Atomic publication; an existing result is never overwritten.
        finally:
            temporary.unlink(missing_ok=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("s2_result", type=Path, help="S2 section 运行生成的 result.json")
    parser.add_argument("--intake-only", action="store_true", help="仅输出原有接收结果")
    parser.add_argument("--config", type=Path, default=ROOT / "src/llm/llm.toml")
    parser.add_argument("--provider", help="选用配置中指定的后端，默认沿用配置的 provider")
    parser.add_argument("--env-file", type=Path, help="加载所选后端的凭证变量")
    parser.add_argument("--shared-definitions", type=Path, help="已有定义列表，或含 definitions 和 notes 的 JSON")
    parser.add_argument("--verification", type=Path, help="按单元标识提供已有场景、方法及证据引用")
    parser.add_argument("--output", type=Path, help="新建结果 JSON，默认输出到 stdout")
    args = parser.parse_args(argv)
    try:
        if args.output is not None and args.output.exists():
            parser.error(f"输出文件已存在 {args.output}")
        if args.intake_only:
            result = read_s2_result(args.s2_result)
            sections = result["section_status"]
        else:
            from src.s3.runtime import GenerationError, run_s3
            def optional(path):
                return read_json(path.read_text(encoding="utf-8")) if path else None
            try:
                model, readiness = run_s3(args.s2_result, config=args.config, provider=args.provider, env_file=args.env_file,
                                          shared_definitions=optional(args.shared_definitions),
                                          verification=optional(args.verification))
            except GenerationError as error:
                deliver({"stage": "S3", "status": "failed", "step": error.stage,
                         "error": str(error), "response": error.response, "diagnostic": error.diagnostic}, args.output)
                print(str(error), file=sys.stderr)
                return 1
            sections = readiness["section_status"]
            result = {"stage": "S3", "status": "constructed", "model": model, "readiness": readiness}
        deliver(result, args.output)
        return int(any(s["status"] == "rejected" for s in sections))
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, f"S3 运行错误：{error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
