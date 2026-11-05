#!/usr/bin/env python3
"""Prepare/run 39 frozen interpretation calls, or import a completed human blind review."""
import argparse
import json
from pathlib import Path
import sys
import tomllib

ROOT = Path(__file__).resolve().parents[2]
for folder in ("src", "src/s3", "evaluation/s3", "scripts"):
    sys.path.insert(0, str(ROOT / folder))
from llm_backend import load_llm_backend
from run_s2 import load_selected_env
from structured_input import digest
from unit_interpretation import prepare, execute, write_new, load_calls, blind_materials, report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("prepare", "run"):
        sub = commands.add_parser(command)
        sub.add_argument("--s2", type=Path, required=True)
        sub.add_argument("--graph", type=Path, required=True)
        sub.add_argument("--output-dir", type=Path, required=True)
        if command == "run":
            sub.add_argument("--config", type=Path, default=ROOT / "src/llm/llm.toml")
            sub.add_argument("--env-file", type=Path)
    sub = commands.add_parser("report")
    sub.add_argument("experiment", type=Path)
    sub.add_argument("--review", type=Path)
    sub.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.output_dir.exists():
        parser.error("output directory must be new")
    if args.command == "report":
        result = report(args.experiment, args.output_dir, args.review)
        print(json.dumps({"decision": result["decision"]}))
        return 0
    plan = prepare(args.s2.resolve(), args.graph.resolve())
    backend = None
    if args.command == "run":
        config = tomllib.loads(args.config.read_text())
        selected = config["providers"][config["provider"]]
        if args.env_file:
            load_selected_env(args.env_file, selected["api_key_env"])
        backend = load_llm_backend(args.config)
        # Record safe effective configuration only, never credentials or URLs.
        plan["model_config"] = {"model": backend.model, "schema_mode": backend.schema_mode,
                                "timeout_seconds": backend.timeout, "config_sha256": digest(args.config.read_bytes()),
                                "sampling": "server defaults", "response_schema": None, "tools": [], "max_tokens": None}
    plan["command"] = [str(v) for v in (argv if argv is not None else sys.argv[1:])]
    args.output_dir.mkdir(parents=True)
    write_new(args.output_dir / "experiment.json", plan)
    if backend:
        try:
            execute(plan, backend, args.output_dir)
        finally:
            blind_materials(plan, load_calls(args.output_dir), args.output_dir)
            report(args.output_dir, args.output_dir / "report")
    print(json.dumps({"status": "completed" if backend else "prepared", "output_dir": str(args.output_dir)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
