#!/usr/bin/env python3
"""Run the scoped-v3 S3 interpretation experiment; no automatic acceptance."""
import argparse
import json
from pathlib import Path
import sys
import time
import tomllib

ROOT = Path(__file__).resolve().parents[2]
for folder in ("src", "src/s3", "evaluation/s3", "scripts"):
    sys.path.insert(0, str(ROOT / folder))
from structured_input import digest, load_structured
from json_output import read_json
from llm_backend import LLMBackendError, LLMMessage, load_llm_backend
from scoped_semantic_recovery import make_input, audit


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("s2_json", type=Path)
    parser.add_argument("--graph", type=Path, required=True)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--arm", choices=["both", "s2_only", "with_evidence"], default="both")
    parser.add_argument("--repeat", type=int, choices=range(1, 3), default=2)
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument("--protocol", choices=["scoped-v3"], default="scoped-v3")
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.output_dir.exists():
        parser.error("output directory must not exist")
    prompt_path = ROOT / "evaluation/s3/prompts/scoped_semantic_recovery_v3.txt"
    rubric_path = ROOT / "evaluation/s3/cases/scoped-semantic-recovery-v3-rubric.json"
    input_builder, auditor = make_input, audit
    try:
        packet = load_structured(args.s2_json, graph_path=args.graph.resolve())
        rubric = json.loads(rubric_path.read_text())
        if packet["source_s2_sha256"] != rubric["source_s2_sha256"]:
            raise ValueError("experiment rubric pinned to different S2 input")
        if not args.prepare_only:
            if not args.config:
                raise ValueError("config required")
            if args.env_file:
                from run_s2 import load_selected_env
                config = tomllib.loads(args.config.read_text())
                load_selected_env(args.env_file, config["providers"][config["provider"]]["api_key_env"])
            backend = load_llm_backend(args.config)
        prompt = prompt_path.read_text()
        arms = ["s2_only", "with_evidence"] if args.arm == "both" else [args.arm]
        inputs = {arm: input_builder(packet, arm) for arm in arms}
        result = {"experiment": rubric["experiment"], "status": "prepared", "calls": [],
                  "source_s2_sha256": packet["source_s2_sha256"], "source_graph_sha256": packet["source_graph_sha256"],
                  "rubric_sha256": digest(rubric_path.read_bytes()), "prompt": prompt,
                  "prompt_sha256": digest(prompt.encode()), "inputs": inputs,
                  "repeat_per_condition": args.repeat, "planned_calls": len(arms) * args.repeat,
                  "semantic_grading": "pending_manual_review", "automatic_repairs": 0,
                  "implementation_sha256": {str(p.relative_to(ROOT)): digest(p.read_bytes()) for p in (
                      Path(__file__).resolve(), ROOT / "evaluation/s3/scoped_semantic_recovery.py",
                      ROOT / "src/s3/structured_input.py", ROOT / "src/llm_backend.py")}}
        args.output_dir.mkdir(parents=True)
        stream = (args.output_dir / "experiment.json").open("x")
    except (ValueError, KeyError, TypeError, OSError) as error:
        print(json.dumps({"status": "startup_failed", "error_type": type(error).__name__}))
        return 1

    def checkpoint():
        stream.seek(0)
        json.dump(result, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")
        stream.truncate()
        stream.flush()

    code = 0
    try:
        checkpoint()
        if not args.prepare_only:
            result["status"] = "running"
            # Alternate input conditions by repeat; each call has a fresh conversation.
            for repeat in range(1, args.repeat + 1):
                for arm in arms:
                    payload = json.dumps(inputs[arm], ensure_ascii=False)
                    call = {"id": f"{arm}-{repeat}", "arm": arm, "repeat": repeat,
                            "model": backend.model, "status": "requesting",
                            "request_sha256": digest((prompt + "\n" + payload).encode())}
                    result["calls"].append(call)
                    checkpoint()
                    print(json.dumps({"call": call["id"], "status": "requesting"}), flush=True)
                    started = time.monotonic()
                    try:
                        response = backend.generate([LLMMessage("system", prompt), LLMMessage("user", payload)])
                    except LLMBackendError as error:
                        call.update(status="backend_error", elapsed_seconds=round(time.monotonic()-started, 3),
                                    backend_error={k: v for k, v in error.details.items()
                                                   if k in {"category", "http_status", "cause_type"}})
                        raise
                    call["elapsed_seconds"] = round(time.monotonic()-started, 3)
                    if getattr(backend, "_api_key", None) and backend._api_key in (response.content or ""):
                        call["status"] = "rejected_sensitive_response"
                        raise ValueError("sensitive response")
                    call.update(status="received", content=response.content)
                    call["usage"] = {k: v for k, v in response.metadata.get("usage", {}).items()
                                     if k in {"prompt_tokens", "completion_tokens", "total_tokens"} and type(v) is int}
                    checkpoint()
                    try:
                        if response.tool_calls:
                            raise ValueError("unexpected tool call")
                        call["proposal"] = read_json(response.content)
                        call["audit"] = auditor(call["proposal"], packet, inputs[arm])
                        call["status"] = "audited"
                    except (ValueError, KeyError, TypeError):
                        call.update(status="invalid_output", audit={"status": "failed", "semantic_correctness": "not_assessed"})
                    checkpoint()
                    print(json.dumps({"call": call["id"], "status": call["status"],
                                      "audit": call["audit"]["status"]}), flush=True)
            result["status"] = "completed"
    except (LLMBackendError, ValueError, OSError) as error:
        result.update(status="failed", error_type=type(error).__name__)
        code = 1
    except KeyboardInterrupt:
        result["status"], code = "interrupted", 130
    finally:
        checkpoint()
        stream.close()
    print(json.dumps({"status": result["status"], "calls": len(result["calls"]), "output_dir": str(args.output_dir)}))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
