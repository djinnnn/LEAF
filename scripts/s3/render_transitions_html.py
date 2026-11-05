#!/usr/bin/env python3
"""Render a saved S3 configuration graph as a standalone, offline HTML explorer."""
import argparse
import hashlib
import json
from pathlib import Path


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def build_payload(graph_path, composition_path=None):
    graph = read_json(graph_path)
    states, edges = graph["states"], graph["edges"]
    initial = graph["initial"]
    if not isinstance(states, list) or not states or not isinstance(edges, list):
        raise ValueError("expected a nonempty states list and an edges list")
    if type(initial) is not int or not 0 <= initial < len(states):
        raise ValueError("invalid initial configuration index")
    if type(graph.get("complete")) is not bool:
        raise ValueError("graph must declare whether exploration is complete")
    for state in states:
        for key in ("facts", "used_events", "activations", "obligations", "violations"):
            if not isinstance(state.get(key), list):
                raise ValueError(f"configuration requires a {key} list")
    for edge in edges:
        if any(type(edge.get(k)) is not int or not 0 <= edge[k] < len(states) for k in ("from", "to")):
            raise ValueError("edge endpoint is not a configuration index")
        if not isinstance(edge.get("id"), str):
            raise ValueError("edge requires an operation/event ID")

    ir = read_json(composition_path) if composition_path else None
    if ir is not None:
        canonical = json.dumps(ir, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        if hashlib.sha256(canonical.encode()).hexdigest() != graph.get("executable_ir_sha256"):
            raise ValueError("composition.json does not match this transition graph")
    return {
        "name": graph_path.parent.name,
        "graph": graph,
        "metadata": None if ir is None else {
            "mode": ir.get("profile", {}).get("model_role", "unspecified"),
            "operations": ir.get("operations", []),
            "environment": ir.get("environment", []),
            "obligations": ir.get("obligations", []),
            "constraints": ir.get("semantic_constraints", []),
            "unresolved": ir.get("semantic_unresolved", []),
            "blockers": ir.get("blockers", []),
            "connection_gaps": ir.get("connectivity", {}).get("gaps", []),
            "out_of_scope": ir.get("out_of_scope", []),
            "assumptions": ir.get("assumptions", {}),
        },
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="S3 output directory or transitions.json")
    parser.add_argument("--composition", type=Path, help="Defaults to sibling composition.json if present")
    parser.add_argument("--output", type=Path, required=True, help="New HTML file; existing files are never overwritten")
    args = parser.parse_args(argv)
    graph_path = args.input / "transitions.json" if args.input.is_dir() else args.input
    composition_path = args.composition
    if composition_path is None and graph_path.with_name("composition.json").is_file():
        composition_path = graph_path.with_name("composition.json")
    try:
        if args.output.exists():
            raise ValueError("output already exists; choose a new HTML path")
        if args.output.suffix.lower() != ".html":
            raise ValueError("output must have an .html extension")
        payload = build_payload(graph_path, composition_path)
        template = Path(__file__).with_name("s3_transitions_viewer.html").read_text(encoding="utf-8")
        # JSON is data, never executable markup. Escape HTML script terminators.
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        encoded = encoded.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as stream:
            stream.write(template.replace("__S3_DATA__", encoded))
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(1, f"S3 visualization failed: {error}\n")
    print(json.dumps({"output": str(args.output.resolve()), "states": len(payload["graph"]["states"]),
                      "transitions": len(payload["graph"]["edges"]),
                      "composition_loaded": composition_path is not None}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
