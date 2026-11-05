#!/usr/bin/env python3
"""Offline, source-pinned compile probes for scoped-v3 candidates; no API or installation."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src/s3"))
sys.path.insert(0, str(ROOT / "evaluation/s3"))
from structured_input import digest, load_structured
from executable_contracts import load_graph
from scoped_semantic_recovery import make_input, compile_probe


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("experiment", type=Path)
    parser.add_argument("--s2", type=Path, required=True)
    parser.add_argument("--graph", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.output_dir.exists():
        parser.error("output directory must not exist")
    packet = load_structured(args.s2, graph_path=args.graph.resolve())
    graph = load_graph(args.s2, packet, args.graph.resolve())
    raw = args.experiment.read_bytes()
    saved = json.loads(raw)
    protocols = {"scoped-semantic-recovery-v3": "scoped-v3"}
    if (saved["experiment"] not in protocols
            or saved["source_s2_sha256"] != packet["source_s2_sha256"]
            or saved["source_graph_sha256"] != packet["source_graph_sha256"]):
        parser.error("experiment protocol or pinned sources differ")
    for arm, supplied in saved["inputs"].items():
        if supplied != make_input(packet, arm, protocols[saved["experiment"]]):
            parser.error("saved input differs from current scoped input contract")
    args.output_dir.mkdir(parents=True)

    def write(path, data):
        with path.open("x") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")

    manifest = {"experiment_sha256": digest(raw), "calls": [], "implementation_sha256": {
        str(p.relative_to(ROOT)): digest(p.read_bytes()) for p in (
            Path(__file__).resolve(), ROOT / "evaluation/s3/scoped_semantic_recovery.py",
            ROOT / "evaluation/s3/rfc9250_contract_profile.py",
            ROOT / "src/s3/executable_composition.py",
            ROOT / "src/s3/executable_contracts.py",
            ROOT / "src/s3/satisfaction_semantics.py",
            ROOT / "src/s3/constraint_composition.py",
            ROOT / "src/s3/composition_checks.py")}}
    for i, call in enumerate(saved["calls"]):
        supplied = saved["inputs"][call["arm"]]
        result = compile_probe(call.get("proposal"), packet, supplied, graph)
        folder = args.output_dir / f"call-{i + 1}"
        folder.mkdir()
        profile = result.pop("experimental_profile", None)
        if profile is not None:
            write(folder / "experimental-profile.json", profile)
            result["profile_sha256"] = digest((folder / "experimental-profile.json").read_bytes())
            result["selected_units"] = profile["unit_ids"]
        write(folder / "probe.json", result)
        manifest["calls"].append({"id": call["id"], "directory": folder.name,
                                  "status": result["status"], "selected_units": result.get("selected_units", [])})
    write(args.output_dir / "manifest.json", manifest)
    print(json.dumps({"output_dir": str(args.output_dir), "calls": manifest["calls"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
