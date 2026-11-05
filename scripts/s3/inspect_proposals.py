#!/usr/bin/env python3
"""Recheck saved S3 proposals offline; structural metrics are not quality scores."""

import argparse
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
for folder in ("src", "src/s3"):
    sys.path.insert(0, str(ROOT / folder))

from structured_input import index_unit
from structured_composition import validate_composition


def inspect(path):
    raw = path.read_bytes()
    run = json.loads(raw)
    calls = run["calls"]
    packet = run.get("input", {})
    row = {
        "path": str(path.resolve()), "sha256": hashlib.sha256(raw).hexdigest(),
        "status": run["status"], "strategy": run["strategy"],
        "source_s2_sha256": packet.get("source_s2_sha256"),
        "unit_ids": [u["semantic_unit_id"] for u in packet.get("units", [])],
        "calls": len(calls),
        "recorded_call_seconds": round(sum(c.get("elapsed_seconds", 0) for c in calls), 3),
        "invalid_calls": [c.get("validation_error") for c in calls if c["status"] == "invalid"],
        "prompt_hashes": sorted({c["prompt_sha256"] for c in calls}),
        "current_contract": "no_final_proposal",
    }
    if "composition" not in run:
        return row
    final = run["composition"]
    try:
        indexed = [index_unit(u, f"u{i}") for i, u in enumerate(packet["units"])]
        if (packet["nodes"] != [n for part in indexed for n in part["nodes"]]
                or packet["bindings"] != [b for part in indexed for b in part["bindings"]]
                or packet["roots"] != [part["root"] for part in indexed]):
            raise ValueError("source index differs from original trees")
        contexts = {n["id"]: {k: n[k] for k in ("path", "ancestors", "environment")}
                    for n in packet["nodes"]}
        if final["inherited_contexts"] != contexts or final["transition_ready"] is not False:
            raise ValueError("inherited contexts or readiness changed")
        validate_composition(final["proposal"], packet)
        row["current_contract"] = "pass"
    except (ValueError, KeyError, TypeError):
        row["current_contract"] = "fail"
    proposal = final["proposal"]
    owners = {n["id"]: n["unit_id"] for n in packet["nodes"] + packet["bindings"]}
    row["cross_unit_links"] = [
        {"id": link["id"], "kind": link["kind"], "status": link["status"]}
        for link in proposal["links"]
        if len({owners.get(p) for p in link["participants"]}) > 1
    ]
    row["same_occurrence_links"] = [
        {"id": link["id"], "status": link["status"]}
        for link in proposal["links"] if link["kind"] == "same_occurrence"
    ]
    row["behavior_count"] = len(proposal["behaviors"])
    row["coverage_dispositions"] = [c["disposition"] for c in proposal["coverage"]]
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", type=Path, nargs="+")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = {
        "boundary": "Offline structural recheck only. Link counts are not semantic correctness "
                    "or recall. Timing is observed provider latency, not a controlled benchmark.",
        "validator_sha256": hashlib.sha256(
            (ROOT / "src/s3/structured_composition.py").read_bytes()).hexdigest(),
        "runs": [inspect(path) for path in args.runs],
    }
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    print(json.dumps({"runs": len(report["runs"]), "output": str(args.output)}))


if __name__ == "__main__":
    main()
