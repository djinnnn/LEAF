"""Read-only, version-pinned S2 input and scoped expression references for S3.

The index is a view of the original tree, not a new extraction or a Registry.
Local bindings, expression occurrences and runtime identities are distinct.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys

_ROOT = Path(__file__).resolve().parents[2]
for _directory in ("src/requirement-extraction", "src/retrieval"):
    if str(_ROOT / _directory) not in sys.path:
        sys.path.insert(0, str(_ROOT / _directory))

from structured_requirement import (  # noqa: E402
    STRUCTURED_OUTPUT_SCHEMA, validate_candidate,
)
from json_output import read_json  # noqa: E402


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def child_path(path: str, key: str) -> str:
    return path + "/" + key.replace("~", "~0").replace("/", "~1")


def index_unit(unit: dict, prefix: str) -> dict:
    """Index every expression and its lexical scope without changing the tree.

    ancestor IDs retain operator argument positions, including purpose arguments,
    quantifier restrictions and choice membership. A call is not necessarily an
    executable operation. References resolve to declarations, not global names.
    """
    nodes, bindings = [], []

    def visit(node, path, env, ancestors, edge):
        node_id = f"{prefix}n{len(nodes)}"
        row = {
            "id": node_id, "unit_id": unit["semantic_unit_id"], "path": path,
            "kind": node["kind"], "ancestors": list(ancestors), "edge": edge,
            "environment": dict(env),
        }
        nodes.append(row)
        kind = node["kind"]
        local = dict(env)
        if kind == "scope":
            for name, concept in node["bindings"].items():
                binding_id = f"{prefix}b{len(bindings)}"
                bindings.append({"id": binding_id, "unit_id": unit["semantic_unit_id"],
                                 "path": child_path(path + "/bindings", name),
                                 "name": name, "concept": concept})
                local[name] = binding_id
        elif kind == "quantify":
            name = node["variable"]["name"]
            binding_id = f"{prefix}b{len(bindings)}"
            bindings.append({"id": binding_id, "unit_id": unit["semantic_unit_id"],
                             "path": path + "/variable", **node["variable"]})
            local[name] = binding_id
        elif kind == "ref":
            row["declaration"] = env[node["name"]]
        if kind in ("call", "op", "field"):
            row["name"] = node["name"]
        if kind == "call":
            row["argument_roles"] = list(node["args"])
        if kind == "op" and node["name"] == "norm":
            row["normative_keyword"] = unit["provenance"]["normative_keyword"]

        def descend(value, target, role):
            if isinstance(value, dict) and "kind" in value:
                visit(value, target, local, ancestors + [node_id], role)
            elif isinstance(value, list):
                for i, item in enumerate(value):
                    descend(item, f"{target}/{i}", f"{role}/{i}")
            elif isinstance(value, dict):
                for key, item in value.items():
                    descend(item, child_path(target, key), f"{role}/{key}")

        for key in ("context", "body", "restriction", "owner", "args"):
            if key in node:
                descend(node[key], path + "/" + key, key)
        return node_id

    root = visit(unit["requirement"], "/requirement", {}, [], "root")
    return {"root": root, "nodes": nodes, "bindings": bindings}


def load_structured(path: Path, unit_ids: list[str] | None = None,
                    graph_path: Path | None = None) -> dict:
    """Validate exported accepted versions against their actual supplied evidence.

    Does not load credentials, call a model, or accept a same-ID graph silently.
    Other accepted anchors can be omitted intentionally by selecting unit IDs.
    """
    raw = path.read_bytes()
    payload = read_json(raw.decode("utf-8"))
    if (payload.get("stage") != "S2" or payload.get("schema_version") != 2
            or payload.get("representation") != "structured_requirement_reviewed"):
        raise ValueError("expected reviewed structured S2 representation")
    schema_hash = digest(json.dumps(STRUCTURED_OUTPUT_SCHEMA, sort_keys=True).encode())
    if payload.get("schema_sha256") != schema_hash:
        raise ValueError("structured S2 schema version differs; explicit migration required")
    graph_path = graph_path or Path(payload["source_graph"])
    if not graph_path.is_absolute():
        graph_path = path.parent / graph_path
    graph_raw = graph_path.read_bytes()
    if digest(graph_raw) != payload["source_graph_sha256"]:
        raise ValueError("source graph hash mismatch")
    graph = read_json(graph_raw.decode("utf-8"))
    blocks = {b["id"]: b["text"] for b in graph["blocks"]}
    exports = payload["semantic_units"]
    exported_ids = [u["semantic_unit_id"] for u in exports]
    if len(exported_ids) != len(set(exported_ids)):
        raise ValueError("duplicate exported SU IDs")
    selected_ids = exported_ids if unit_ids is None else unit_ids
    if (not selected_ids or len(selected_ids) != len(set(selected_ids))
            or set(selected_ids) - set(exported_ids)):
        raise ValueError("select nonempty unique exported SU IDs")
    selected = [u for u in exports if u["semantic_unit_id"] in selected_ids]
    supplied_by_anchor = {}

    def collect(value, sources):
        if isinstance(value, dict):
            block_id = value.get("id")
            if isinstance(block_id, str) and block_id in blocks and "text" in value:
                if value["text"] != blocks[block_id]:
                    raise ValueError("retrieved text differs from pinned graph")
                sources[block_id] = blocks[block_id]
            for v in value.values():
                collect(v, sources)
        elif isinstance(value, list):
            for v in value:
                collect(v, sources)

    for unit in selected:
        anchor = unit["provenance"]["anchor_id"]
        runs = [r for r in payload["anchor_runs"] if r["anchor_id"] == anchor]
        if (len(runs) != payload["repeat"]
                or [r["repeat"] for r in runs] != list(range(1, payload["repeat"] + 1))
                or any(r["status"] != "accepted" for r in runs)):
            raise ValueError("selected anchor is not accepted in every requested repeat")
        final = runs[-1]["attempts"][-1]
        if final["review"]["decision"] != "pass" or unit not in final["extraction"]["semantic_units"]:
            raise ValueError("export differs from final accepted candidate")
        if unit["issues"]:
            raise ValueError("accepted export contains unresolved S2 issues")
        source_block = unit["provenance"]["source_block_id"]
        sources = {source_block: blocks[source_block]}
        for attempt in runs[-1]["attempts"]:
            for entry in attempt["extraction_trace"]:
                for result in entry.get("tool_results", []):
                    collect(result["result"], sources)
            # A previous review can supply context for a later extraction.
            if attempt is not final:
                for entry in attempt["review_trace"]:
                    for result in entry.get("tool_results", []):
                        collect(result["result"], sources)
        validate_candidate({k: unit[k] for k in ("requirement", "evidence", "issues")},
                           sources=sources)
        supplied_by_anchor[anchor] = sources

    indices = [index_unit(u, f"u{i}") for i, u in enumerate(selected)]
    cited_ids = {e["source_id"] for u in selected for e in u["evidence"]}
    return {
        "representation": "scoped_composition_input",
        "source_s2": str(path.resolve()), "source_s2_sha256": digest(raw),
        "source_graph_sha256": digest(graph_raw), "schema_sha256": schema_hash,
        "units": selected, "roots": [i["root"] for i in indices],
        "nodes": [n for i in indices for n in i["nodes"]],
        "bindings": [b for i in indices for b in i["bindings"]],
        "sources": [{"source_id": key, "text": blocks[key]} for key in sorted(cited_ids)],
        "boundary": "Only selected accepted S2 versions; no global completeness or runtime identity claim.",
    }


def expression(packet: dict, node_id: str) -> dict:
    row = next(n for n in packet["nodes"] if n["id"] == node_id)
    unit = next(u for u in packet["units"] if u["semantic_unit_id"] == row["unit_id"])
    value = unit
    for part in row["path"].split("/")[1:]:
        token = part.replace("~1", "/").replace("~0", "~")
        value = value[int(token)] if isinstance(value, list) else value[token]
    return value
