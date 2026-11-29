#!/usr/bin/env python3
"""Reviewed structured S2 / saved S3 -> executable finite composition -> Maude."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
for folder in ("src", "src/s3", "evaluation/s3", "src/formal-synthesis"):
    sys.path.insert(0, str(ROOT / folder))

from structured_input import load_structured, digest
from structured_composition import validate_composition
from executable_contracts import load_graph, sha
from executable_composition import lower
from finite_execution import explore
from finite_maude import emit, verify
from rfc9250_contract_profile import make_profile
from verification_feedback import feedback
from graph_checks import check_graph
from requirement_coverage import inventory
from satisfaction_semantics import check_semantics


def write(path, value):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    if "--scenario-file" in argv or any(a.startswith("--scenario-file=") for a in argv):
        import run_s3
        import run_s4
        parser = argparse.ArgumentParser(description="Formal S2 section or saved S3 model to Maude")
        parser.add_argument("input", type=Path)
        parser.add_argument("--scenario-file", required=True)
        parser.add_argument("--output-dir", required=True, type=Path)
        parser.add_argument("--provider")
        parser.add_argument("--config", type=Path)
        parser.add_argument("--env-file", type=Path)
        parser.add_argument("--maude", default="maude")
        parser.add_argument("--timeout", default="60")
        args = parser.parse_args(argv)
        source = args.input
        saved = json.loads(source.read_text())
        if args.output_dir.exists():
            parser.error("output directory already exists")
        args.output_dir.mkdir(parents=True)
        if saved.get("stage") == "S2" and saved.get("variant") == "section":
            source = args.output_dir / "s3.json"
            options = [item for k in ("provider","config","env_file") if getattr(args,k) is not None
                       for item in ("--"+k.replace("_","-"),str(getattr(args,k)))]
            status = run_s3.main([str(args.input), "--output", str(source), *options])
            if status:
                return status
        return run_s4.main([str(source), "--scenario-file",args.scenario_file, "--output-dir",
                            str(args.output_dir / "s4"), "--maude",args.maude,"--timeout",args.timeout])
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("s2_json", type=Path)
    parser.add_argument("--composition", type=Path, help="Optional saved structured S3 proposal")
    parser.add_argument("--contract-profile", type=Path, help="Explicit finite interpretation JSON")
    parser.add_argument("--include-message-id", action="store_true",
                        help="Extend the built-in profile with query preparation and Message ID assignment")
    parser.add_argument("--model-role", choices=["normative", "monitor"],
                        help="Enforce semantic constraints or retain violations for checking")
    parser.add_argument("--scenario", choices=["queue_then_failure", "early_failure", "idle"],
                        default="queue_then_failure")
    parser.add_argument("--graph", type=Path)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--max-states", type=int, default=10000)
    parser.add_argument("--s3-only", action="store_true",
                        help="Generate and diagnose Config transitions without invoking S4")
    parser.add_argument("--maude", default="maude")
    parser.add_argument("--timeout", type=int, default=60)
    args = parser.parse_args(argv)
    if args.include_message_id and args.contract_profile:
        parser.error("--include-message-id only applies to the built-in contract profile")
    if args.graph is not None:
        # CLI paths are relative to the caller, saved S2 paths to the S2 file.
        args.graph = args.graph.resolve()
    if args.output_dir.exists():
        parser.error("output directory must not exist")
    args.output_dir.mkdir(parents=True)
    report = {"status": "running", "stage": "S3" if args.s3_only else "S3-S4",
              "s4_status": "not_requested" if args.s3_only else "pending",
              "implementation_sha256": {
        str(p.relative_to(ROOT)): digest(p.read_bytes()) for p in [
            Path(__file__).resolve(),
            ROOT / "src/s3/executable_contracts.py",
            ROOT / "src/s3/executable_composition.py",
            ROOT / "src/s3/constraint_composition.py",
            ROOT / "src/s3/composition_checks.py",
            ROOT / "src/s3/requirement_coverage.py",
            ROOT / "src/s3/satisfaction_semantics.py",
            ROOT / "evaluation/s3/finite_execution.py",
            ROOT / "evaluation/s3/graph_checks.py",
            ROOT / "evaluation/s3/rfc9250_contract_profile.py",
            ROOT / "src/formal-synthesis/verification_feedback.py",
            ROOT / "src/formal-synthesis/finite_maude.py"]}}
    code = 1
    try:
        proposal = None
        saved = json.loads(args.composition.read_text()) if args.composition else None
        ids = [u["semantic_unit_id"] for u in saved["input"]["units"]] if saved else None
        packet = load_structured(args.s2_json, ids, args.graph)
        if saved:
            if ({k: v for k, v in saved["input"].items() if k != "source_s2"} !=
                    {k: v for k, v in packet.items() if k != "source_s2"}
                    or saved["status"] != "proposed"):
                raise ValueError("saved proposal differs from the validated S2 input")
            proposal = saved["composition"]["proposal"]
            validate_composition(proposal, packet)
            report["composition_sha256"] = digest(args.composition.read_bytes())
        profile = (json.loads(args.contract_profile.read_text()) if args.contract_profile
                   else make_profile(packet, args.scenario, include_message_id=args.include_message_id))
        if args.model_role:
            profile["model_role"] = args.model_role
        graph = load_graph(args.s2_json, packet, args.graph)
        ir = lower(packet, profile, graph, proposal)
        write(args.output_dir / "composition.json", ir)
        write(args.output_dir / "semantics.json", {"constraints": ir["semantic_constraints"],
              "unresolved": ir["semantic_unresolved"], "transition_ready": ir["transition_ready"],
              "model_role": profile.get("model_role", "normative")})
        coverage = inventory(packet, profile, graph, ir)
        write(args.output_dir / "coverage.json", coverage)
        report["requirement_coverage"] = coverage["summary"]
        checks = {"source": ir["source_check"], "connectivity": ir["connectivity"],
                  "graph": {"status": "not_generated"}, "semantics": {"status": "not_generated"}}
        report.update(source_s2_sha256=packet["source_s2_sha256"],
                      profile_sha256=sha(profile), out_of_scope=ir["out_of_scope"],
                      assumptions=ir["assumptions"],
                      requirement_instances=len(ir["requirement_instances"]),
                      relations=len(ir["relations"]), operation_templates=len(ir["operations"]),
                      source_check=ir["source_check"]["status"],
                      connection_gaps=len(ir["connectivity"]["gaps"]))
        if not ir["transition_ready"]:
            report.update(status="blocked", blockers=ir["blockers"])
        else:
            transition_graph = explore(ir, args.max_states)
            write(args.output_dir / "transitions.json", transition_graph)
            checks["graph"] = check_graph(ir, transition_graph)
            checks["semantics"] = check_semantics(ir, transition_graph)
            report.update(states=len(transition_graph["states"]), transitions=len(transition_graph["edges"]),
                          exhaustive=transition_graph["complete"],
                          semantic_check=checks["semantics"]["status"],
                          semantic_findings=len(checks["semantics"]["findings"]),
                          composition_findings=transition_graph["composition_findings"])
            if checks["graph"]["status"] == "failed":
                report.update(status="preservation_failed", graph_errors=checks["graph"]["errors"])
            elif not transition_graph["complete"]:
                report["status"] = "incomplete"
            elif args.s3_only:
                report.update(status="composed_with_findings" if
                              (transition_graph["composition_findings"]["findings"] or
                               checks["semantics"]["findings"]) else
                              "composed_with_gaps" if (ir["connectivity"]["gaps"] or
                                                       checks["semantics"]["unexercised_units"]) else "composed",
                              stage="S3", s4_status="not_requested")
                code = 0 if report["status"] == "composed" else 2
            else:
                module, mapping = emit(ir, transition_graph)
                with (args.output_dir / "model.maude").open("x", encoding="utf-8") as stream:
                    stream.write(module)
                write(args.output_dir / "source-map.json", mapping)
                verification = verify(args.output_dir / "model.maude", mapping,
                                      executable=args.maude, timeout=args.timeout)
                write(args.output_dir / "verification.json", verification)
                semantic_feedback = feedback(ir, verification, graph)
                write(args.output_dir / "feedback.json", semantic_feedback)
                report.update(status=verification["status"],
                              s4_status=verification["status"],
                              feedback_tasks=len(semantic_feedback["tasks"]),
                              properties=[{"id": c["id"], "status": c["status"]}
                                          for c in verification["checks"]])
                code = 0 if verification["status"] == "verified" else 2
                if verification["status"] == "verified" and (ir["connectivity"]["gaps"] or
                                                             checks["semantics"]["unexercised_units"]):
                    report["status"], code = "verified_with_gaps", 2
        write(args.output_dir / "checks.json", checks)
    except (ValueError, KeyError, TypeError, OSError) as error:
        report.update(status="failed", error_type=type(error).__name__, error=str(error))
    finally:
        write(args.output_dir / "report.json", report)
    print(json.dumps({"status": report["status"], "output_dir": str(args.output_dir)}, ensure_ascii=False))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
