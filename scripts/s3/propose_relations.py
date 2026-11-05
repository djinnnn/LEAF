#!/usr/bin/env python3
"""Prepare or compose reviewed structured S2; never overwrite an existing run."""

import argparse
import json
from pathlib import Path
import sys
import tomllib

ROOT = Path(__file__).resolve().parents[2]
for folder in ("src", "src/s3", "src/retrieval",
               "src/rfc-preprocessor", "src/requirement-extraction", "scripts"):
    sys.path.insert(0, str(ROOT / folder))

from llm_backend import LLMBackendError, load_llm_backend
from structured_input import digest, load_structured
from structured_composition import compose_structured


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("s2_json", type=Path)
    parser.add_argument("--unit-id", action="append")
    parser.add_argument("--graph", type=Path, help="Optional relocation; hash must still match")
    parser.add_argument("--strategy", choices=["direct", "relations_first"], default="relations_first")
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument("--max-repairs", type=int, choices=range(3), default=1,
                        help="Structural/source-guided repairs per stage; zero for unassisted comparisons")
    parser.add_argument("--config", type=Path)
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    result = {"stage": "S3", "schema_version": 1, "representation": "scoped_composition",
              "status": "preparing", "strategy": args.strategy,
              "max_repairs_per_stage": args.max_repairs, "calls": [],
              "implementation_sha256": {
                  name: digest((ROOT / name).read_bytes()) for name in (
                      "scripts/s3/propose_relations.py",
                      "src/s3/structured_input.py",
                      "src/s3/composition_input.py",
                      "src/s3/structured_composition.py")}}
    try:
        if args.output.exists():
            raise ValueError("output already exists")
        packet = load_structured(args.s2_json, args.unit_id, args.graph)
        result["input"] = packet
        if not args.prepare_only:
            if args.config is None:
                raise ValueError("--config is required for model calls")
            if args.env_file:
                # Reuse the project's literal single-key loader; never source a shell.
                from run_s2 import load_selected_env
                config = tomllib.loads(args.config.read_text(encoding="utf-8"))
                load_selected_env(args.env_file, config["providers"][config["provider"]]["api_key_env"])
            backend = load_llm_backend(args.config)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        stream = args.output.open("x", encoding="utf-8")
    except (ValueError, KeyError, TypeError, OSError) as exc:
        print(f"S3 startup failed ({type(exc).__name__})", file=sys.stderr)
        return 1

    def checkpoint():
        stream.seek(0)
        json.dump(result, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")
        stream.truncate()
        stream.flush()

    code = 0
    try:
        if args.prepare_only:
            result["status"] = "prepared"
        else:
            result["status"] = "running"
            checkpoint()
            result["composition"] = compose_structured(
                packet, backend, strategy=args.strategy, trace=result["calls"], checkpoint=checkpoint,
                max_repairs=args.max_repairs)
            result["status"] = "proposed"
    except (ValueError, KeyError, TypeError, OSError, LLMBackendError) as exc:
        result.update(status="failed", error_type=type(exc).__name__)
        # No provider response body or arbitrary exception text is printed.
        if isinstance(exc, LLMBackendError):
            result["backend_error"] = {k: v for k, v in exc.details.items()
                                       if k in ("category", "http_status", "cause_type")}
        elif isinstance(exc, ValueError):
            # Validator messages are fixed strings; JSON parser may contain input.
            result["validation_error"] = "Output failed structural or source validation."
        code = 1
    except KeyboardInterrupt:
        result["status"] = "interrupted"
        code = 130
    finally:
        checkpoint()
        stream.close()
    print(json.dumps({"status": result["status"], "calls": len(result["calls"]),
                      "units": len(packet["units"]), "output": str(args.output)}))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
