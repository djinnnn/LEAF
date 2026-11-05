"""Small live S3 proposal comparison; never changes the production workflow.

Prepare once, run all/batch-1/batch-2, then compare. A deliberately crossing
partition tests naive batching, without a cross-batch reconciliation model call.
"""
import argparse
from copy import deepcopy
import json
from pathlib import Path
import sys
import tomllib

ROOT = Path(__file__).resolve().parents[2]
for folder in ("src", "src/s3", "scripts"):
    sys.path.insert(0, str(ROOT / folder))

from structured_input import load_structured, digest
from structured_composition import compose_structured, validate_composition
from llm_backend import load_llm_backend, LLMBackendError
from run_s2 import load_selected_env

PAIRS = [
    ("4.1.1-2:A1", "4.1.1-3:A1"),
    ("4.2-5:A1", "4.2-6:A1"),
    ("4.5-2:A1", "4.5-2:A2"),
]


def write(path, value):
    with path.open("x", encoding="utf-8") as f:
        json.dump(value, f, ensure_ascii=False, indent=2)
        f.write("\n")


def subset(packet, ids):
    result = deepcopy(packet)
    result["units"] = [u for u in result["units"] if u["semantic_unit_id"] in ids]
    for key in ("nodes", "bindings"):
        result[key] = [r for r in result[key] if r["unit_id"] in ids]
    node_ids = {n["id"] for n in result["nodes"]}
    result["roots"] = [r for r in result["roots"] if r in node_ids]
    cited = {e["source_id"] for u in result["units"] for e in u["evidence"]}
    result["sources"] = [s for s in result["sources"] if s["source_id"] in cited]
    return result


def prepare(args):
    packet = load_structured(args.s2.resolve())
    pairs = [[f"RFC9250:section-{suffix}:U1" for suffix in pair] for pair in PAIRS]
    selected = {uid for pair in pairs for uid in pair}
    assert selected <= {u["semantic_unit_id"] for u in packet["units"]}
    args.output_dir.mkdir(parents=True, exist_ok=False)
    packets = {"all": subset(packet, selected)}
    for i in range(2):
        packets[f"batch-{i+1}"] = subset(packet, {p[i] for p in pairs})
    assert len(packets["all"]["units"]) == 6
    for name, value in packets.items():
        write(args.output_dir / f"{name}-input.json", value)
    files = [Path(__file__).resolve(), ROOT / "src/s3/structured_composition.py",
             ROOT / "src/s3/composition_input.py", ROOT / "src/llm_backend.py",
             ROOT / "src/s3/prompts/structured_composition.txt",
             ROOT / "src/s3/prompts/structured_relations.txt"]
    write(args.output_dir / "plan.json", {
        "source_s2": str(args.s2.resolve()), "source_s2_sha256": packet["source_s2_sha256"],
        "pairs": pairs, "strategy": "relations_first", "max_repairs": 1,
        "partition": "One member of each diagnostic pair in each batch; boundary stress test.",
        "comparison": "One six-unit run versus union of two three-unit runs; one trial per arm.",
        "execution": "Not run: no matching contract profile supplied; compares proposals only.",
        "controls": "Same model config, source trees, stable full-packet IDs and production prompts; cited sources filtered per batch.",
        "limitations": ["No cross-batch reconciliation", "No semantic gold standard",
                        "No seed/temperature override; sampling variability is not isolated",
                        "Per-request output limits mean total output budget differs"],
        "implementation_sha256": {str(p.relative_to(ROOT)): digest(p.read_bytes()) for p in files},
    })


def run(args):
    plan = json.loads((args.output_dir / "plan.json").read_text())
    for name, expected in plan["implementation_sha256"].items():
        if digest((ROOT / name).read_bytes()) != expected:
            raise ValueError("Implementation changed after experiment preparation")
    packet = json.loads((args.output_dir / f"{args.arm}-input.json").read_text())
    config = tomllib.loads(args.config.read_text())
    load_selected_env(args.env_file, config["providers"][config["provider"]]["api_key_env"])
    backend = load_llm_backend(args.config)
    result = {"status": "running", "arm": args.arm, "input": packet, "calls": []}
    with (args.output_dir / f"{args.arm}.json").open("x", encoding="utf-8") as stream:
        def checkpoint():
            stream.seek(0)
            json.dump(result, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.truncate()
            stream.flush()
        checkpoint()
        try:
            result["composition"] = compose_structured(
                packet, backend, strategy=plan["strategy"], trace=result["calls"],
                checkpoint=checkpoint, max_repairs=plan["max_repairs"])
            result["status"] = "proposed"
        except (ValueError, KeyError, TypeError, OSError, LLMBackendError) as error:
            result.update(status="failed", error_type=type(error).__name__)
            if isinstance(error, LLMBackendError):
                result["backend_error"] = {k: v for k, v in error.details.items()
                                           if k in {"category", "cause_type", "http_status"}}
        finally:
            checkpoint()
    print(json.dumps({"arm": args.arm, "status": result["status"], "calls": len(result["calls"])}))


def compare(args):
    runs = {a: json.loads((args.output_dir / f"{a}.json").read_text())
            for a in ("all", "batch-1", "batch-2")}
    packet = runs["all"]["input"]
    summary = {"runs": {}, "execution": "not_run_missing_contract_profile"}
    for name, run in runs.items():
        calls = run["calls"]
        summary["runs"][name] = {
            "status": run["status"], "calls": len(calls),
            "repairs": sum(c.get("status") == "invalid" for c in calls),
            "input_characters": sum(c["input_size"]["characters"] for c in calls),
            "elapsed_seconds_received_calls": round(sum(c.get("elapsed_seconds", 0) for c in calls), 3),
            "usage": {key: sum(c.get("usage", {}).get(key, 0) for c in calls)
                      for key in ("prompt_tokens", "completion_tokens", "total_tokens")},
            "usage_recorded_calls": sum("usage" in c for c in calls),
        }
    if any(r["status"] != "proposed" for r in runs.values()):
        summary["comparison_status"] = "incomplete"
        write(args.output_dir / "comparison.json", summary)
        print(json.dumps(summary, ensure_ascii=False))
        return
    merged = {k: [] for k in ("annotations", "links", "behaviors", "coverage", "unresolved")}
    for name in ("batch-1", "batch-2"):
        proposal = deepcopy(runs[name]["composition"]["proposal"])
        mapping = {r["id"]: name + ":" + r["id"] for k in ("links", "behaviors") for r in proposal[k]}
        for key in ("links", "behaviors"):
            for row in proposal[key]:
                row["id"] = mapping[row["id"]]
        for row in proposal["coverage"]:
            row["targets"] = [mapping[t] for t in row["targets"]]
        for key in merged:
            merged[key].extend(proposal[key])
    validate_composition(merged, packet)
    write(args.output_dir / "split-merged.json", merged)
    proposals = {"all": runs["all"]["composition"]["proposal"], "split": merged}
    owners = {n["id"]: n["unit_id"] for key in ("nodes", "bindings") for n in packet[key]}
    batches = {u["semantic_unit_id"]: a for a in ("batch-1", "batch-2") for u in runs[a]["input"]["units"]}
    summary["results"] = {}
    for name, proposal in proposals.items():
        validate_composition(proposal, packet)
        links = [{**r, "unit_ids": sorted({owners[p] for p in r["participants"]})} for r in proposal["links"]]
        summary["results"][name] = {
            "annotations": len(proposal["annotations"]), "coverage": len(proposal["coverage"]),
            "behaviors": len(proposal["behaviors"]), "links": links,
            "cross_su_links": sum(len(r["unit_ids"]) > 1 for r in links),
            "cross_batch_links": sum(len({batches[u] for u in r["unit_ids"]}) > 1 for r in links),
            "unresolved": proposal["unresolved"],
        }
    annotations = {k: {r["node"]: r for r in p["annotations"]} for k, p in proposals.items()}
    summary["annotation_category_changes"] = [{"node": n, "unit_id": owners[n],
        "all": annotations["all"][n], "split": annotations["split"][n]}
        for n in annotations["all"] if annotations["all"][n]["category"] != annotations["split"][n]["category"]]
    behaviors = {k: {r["operation"] for r in p["behaviors"]} for k, p in proposals.items()}
    summary["behavior_operations_only_all"] = sorted(behaviors["all"] - behaviors["split"])
    summary["behavior_operations_only_split"] = sorted(behaviors["split"] - behaviors["all"])
    summary["comparison_status"] = "proposal_structure_validated_not_semantically_certified"
    write(args.output_dir / "comparison.json", summary)
    print(json.dumps({"status": summary["comparison_status"], "category_changes": len(summary["annotation_category_changes"])}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arm", choices=("prepare", "all", "batch-1", "batch-2", "compare"), required=True)
    parser.add_argument("--s2", type=Path)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--config", type=Path, default=ROOT / "src/llm/llm.toml")
    parser.add_argument("--env-file", type=Path, default=ROOT / ".env")
    args = parser.parse_args()
    if args.arm == "prepare":
        prepare(args)
    elif args.arm == "compare":
        compare(args)
    else:
        run(args)


if __name__ == "__main__":
    main()
