#!/usr/bin/env python3
"""Run S3 input -> proposals -> explicit contracts -> finite transitions and checks."""
import argparse
from collections import Counter
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
for folder in ("src", "src/s3", "scripts"):
    sys.path.insert(0, str(ROOT / folder))

from structured_input import digest, load_structured
from structured_composition import validate_composition
from executable_contracts import Contracts, load_graph
# 从新位置加载对应阶段的脚本。
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts/s3"))

import propose_relations
import run_s3_s4


def write(path, value):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("s2_json", type=Path)
    parser.add_argument("--graph", type=Path)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--prepare-only", action="store_true", help="Validate and account for input; no API or execution")
    parser.add_argument("--proposal", type=Path, help="Reuse a complete saved proposal for this exact input; no API")
    parser.add_argument("--contract-profile", type=Path, help="Explicit interpretation for this S2 snapshot; no default case")
    parser.add_argument("--config", type=Path)
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--strategy", choices=["direct", "relations_first"], default="relations_first")
    parser.add_argument("--max-repairs", type=int, choices=range(3), default=1)
    parser.add_argument("--max-states", type=int, default=10000)
    args = parser.parse_args(argv)
    if not args.prepare_only and not args.proposal and not args.config:
        parser.error("provide --config for proposals, --proposal to reuse them, or --prepare-only")
    if args.max_states < 1:
        parser.error("--max-states must be positive")
    if args.output_dir.exists():
        parser.error("output directory must not exist")
    args.s2_json = args.s2_json.resolve()
    if args.graph:
        args.graph = args.graph.resolve()
    args.output_dir.mkdir(parents=True)
    report = {"stage": "S3", "status": "running", "s4_status": "not_requested",
              "steps": {key: {"status": "not_started"} for key in ("input", "proposal", "contracts", "execution")},
              "implementation_sha256": {"scripts/s3/run_s3_baseline.py": digest(Path(__file__).read_bytes())},
              "boundary": "Orchestration of existing finite semantics, not automatic contract recovery or symbolic synthesis."}
    active = "input"
    code = 1
    with (args.output_dir / "report.json").open("x", encoding="utf-8") as stream:
        def checkpoint():
            stream.seek(0)
            json.dump(report, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
            stream.truncate()
            stream.flush()

        try:
            report["steps"][active]["status"] = "running"
            checkpoint()
            packet = load_structured(args.s2_json, graph_path=args.graph)
            payload = json.loads(args.s2_json.read_text())
            if digest(args.s2_json.read_bytes()) != packet["source_s2_sha256"]:
                raise ValueError("S2 changed during loading")
            write(args.output_dir / "prepared.json", packet)
            write(args.output_dir / "input-accounting.json", {
                "source_s2_sha256": packet["source_s2_sha256"], "source_status": payload["status"],
                "upstream_statistics": payload.get("statistics", {}),
                "anchor_statuses": dict(Counter(r["status"] for r in payload["anchor_runs"])),
                "not_accepted_runs": [{k: r.get(k) for k in ("anchor_id", "repeat", "status")}
                                      for r in payload["anchor_runs"] if r["status"] != "accepted"],
                "exported_unit_ids": [u["semantic_unit_id"] for u in packet["units"]],
                "boundary": "All accepted exports are included; upstream failures are not S3 successes."})
            report.update(source_s2=str(args.s2_json), source_s2_sha256=packet["source_s2_sha256"],
                          source_graph_sha256=packet["source_graph_sha256"], units=len(packet["units"]))
            report["steps"][active] = {"status": "validated", "artifact": "prepared.json",
                                        "accounting": "input-accounting.json"}
            # Validate and snapshot supplied contracts before spending model calls.
            active = "contracts"
            profile_path = args.output_dir / "contract-profile.json"
            if args.contract_profile:
                profile_raw = args.contract_profile.read_bytes()
                profile = json.loads(profile_raw)
                Contracts(profile, packet, load_graph(args.s2_json, packet, args.graph))
                selected = profile["unit_ids"]
                available = {u["semantic_unit_id"] for u in packet["units"]}
                if not selected or len(selected) != len(set(selected)) or not set(selected) <= available:
                    raise ValueError("profile selects unknown or duplicate units")
                write(profile_path, profile)
                report["steps"][active] = {"status": "supplied", "artifact": profile_path.name,
                    "source": str(args.contract_profile.resolve()), "source_sha256": digest(profile_raw),
                    "selected_units": selected,
                    "boundary": "Structural preflight only; requirement interpretations are checked during composition."}
            else:
                write(args.output_dir / "contract-gaps.json", {
                    "status": "unresolved", "kind": "missing_contract_profile",
                    "source_s2_sha256": packet["source_s2_sha256"],
                    "needed": ["object domains and bindings", "observation and operation contracts",
                               "requirement satisfaction interpretations", "initial facts and environment events"],
                    "requirements": [{"unit_id": u["semantic_unit_id"], "status": "unresolved",
                        "references": [{k: n[k] for k in ("id", "path", "kind", "name") if k in n}
                                       for n in packet["nodes"] if n["unit_id"] == u["semantic_unit_id"]
                                       and n["kind"] in {"call", "field"}]} for u in packet["units"]],
                    "boundary": "Missing supplied interpretation, not evidence that the RFC lacks definitions."})
                report["steps"][active] = {"status": "missing", "artifact": "contract-gaps.json"}
            checkpoint()
            if args.prepare_only:
                report["status"], code = "prepared", 0
            else:
                active = "proposal"
                report["steps"][active]["status"] = "running"
                checkpoint()
                proposal_path = args.proposal or args.output_dir / "proposal.json"
                proposal_code = 0
                if not args.proposal:
                    command = [str(args.s2_json), "--config", str(args.config),
                               "--strategy", args.strategy, "--max-repairs", str(args.max_repairs),
                               "--output", str(proposal_path)]
                    if args.graph:
                        command += ["--graph", str(args.graph)]
                    if args.env_file:
                        command += ["--env-file", str(args.env_file)]
                    proposal_code = propose_relations.main(command)
                if proposal_code:
                    report["status"] = "interrupted" if proposal_code == 130 else "failed"
                    report["steps"][active] = {"status": report["status"], "exit_code": proposal_code,
                                                "artifact": str(proposal_path.resolve())}
                    code = proposal_code
                else:
                    raw = proposal_path.read_bytes()
                    saved = json.loads(raw)
                    normalized = lambda p: {k: v for k, v in p.items() if k != "source_s2"}
                    if saved["status"] != "proposed" or normalized(saved["input"]) != normalized(packet):
                        raise ValueError("proposal must cover exactly the validated input")
                    validate_composition(saved["composition"]["proposal"], packet)
                    if args.proposal:
                        # Preserve a run-local snapshot without modifying the supplied proposal.
                        proposal_path = args.output_dir / "proposal.json"
                        write(proposal_path, saved)
                    report["steps"][active] = {"status": "reused" if args.proposal else "proposed",
                                                "artifact": proposal_path.name, "source_sha256": digest(raw)}
                    checkpoint()
                    if not args.contract_profile:
                        report.update(status="blocked", blocked_at="contracts",
                                      reason="Supply an explicit contract profile for this S2 input and reuse proposal.json.")
                    else:
                        active = "execution"
                        report["steps"][active]["status"] = "running"
                        checkpoint()
                        command = [str(args.s2_json), "--composition", str(proposal_path),
                                   "--contract-profile", str(profile_path), "--s3-only",
                                   "--max-states", str(args.max_states),
                                   "--output-dir", str(args.output_dir / "execution")]
                        if args.graph:
                            command += ["--graph", str(args.graph)]
                        code = run_s3_s4.main(command)
                        executed = json.loads((args.output_dir / "execution/report.json").read_text())
                        report["steps"][active] = {"status": executed["status"], "exit_code": code,
                                                    "artifact": "execution/report.json"}
                        report["status"] = executed["status"]
                        report["result_scope"] = "selected_contract_profile"
                        report["coverage"] = "execution/coverage.json"
        except KeyboardInterrupt:
            report["status"], code = "interrupted", 130
            report["steps"][active]["status"] = "interrupted"
        except (ValueError, KeyError, TypeError, OSError) as error:
            report.update(status="failed", failed_at=active, error_type=type(error).__name__)
            report["steps"][active]["status"] = "failed"
            code = 1
        finally:
            report["exit_code"] = code
            checkpoint()
    print(json.dumps({"status": report["status"], "output_dir": str(args.output_dir)}, ensure_ascii=False))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
