"""Lossless semantic-tree view for model requests; full scoped IR stays local."""
from copy import deepcopy


def compact_input(packet):
    """Embed existing source handles once, instead of repeating the scoped index.

    Removing node_id/binding_ids/declaration from expression nodes recovers the
    exact original units. These decorations never modify the S2 source AST.
    """
    units = deepcopy(packet["units"])
    by_unit = {unit["semantic_unit_id"]: unit for unit in units}
    if len(by_unit) != len(units):
        raise ValueError("duplicate source unit in compact input")
    bindings = {(b["unit_id"], b["path"]): b for b in packet["bindings"]}
    if len(bindings) != len(packet["bindings"]):
        raise ValueError("duplicate source binding in compact input")
    seen = set()
    for row in packet["nodes"]:
        key = (row["unit_id"], row["path"])
        if key in seen:
            raise ValueError("duplicate source node in compact input")
        seen.add(key)
        node = by_unit[row["unit_id"]]
        for part in row["path"].split("/")[1:]:
            token = part.replace("~1", "/").replace("~0", "~")
            node = node[int(token)] if isinstance(node, list) else node[token]
        if node["kind"] != row["kind"] or any(
                key in node for key in ("node_id", "binding_ids", "declaration")):
            raise ValueError("source node differs from the compact input index")
        node["node_id"] = row["id"]
        if row["kind"] == "ref":
            node["declaration"] = row["declaration"]
        elif row["kind"] == "scope":
            node["binding_ids"] = {
                name: bindings[row["unit_id"], row["path"] + "/bindings/" +
                               name.replace("~", "~0").replace("/", "~1")]["id"]
                for name in node["bindings"]}
        elif row["kind"] == "quantify":
            binding = bindings[row["unit_id"], row["path"] + "/variable"]
            node["binding_ids"] = {node["variable"]["name"]: binding["id"]}
    return {
        "representation": "scoped_composition_model_view", "schema_version": 1,
        **{key: packet[key] for key in ("source_s2_sha256", "source_graph_sha256", "schema_sha256")
           if key in packet},
        "units": units, "sources": deepcopy(packet["sources"]),
    }
