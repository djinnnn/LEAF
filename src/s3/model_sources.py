"""Address the indexed S2 trees without asking a generator to reproduce them."""

from .model_terms import require
from .model_format import SORTS
from .semantic_structure import _child


class Sources:
    def __init__(self, indexed_units):
        self.units = {}
        self.prompt = []
        self.nodes = {}
        self.roots = {}
        for index, entry in enumerate(indexed_units):
            self._unit(f"u{index}", entry)

    def _unit(self, uid, entry):
        unit = entry["unit"]
        locations, declarations, declaration_at, ref_at, expression_at = {}, {}, {}, {}, {}
        for i, (path, declaration) in enumerate(entry["declarations"].items()):
            key = f"{uid}.v{i}"
            locations[key] = path
            declarations[key] = {**declaration, "path": path}
            declaration_at[path] = key
            ref_at.update({ref: key for ref in declaration["references"]})
            self.nodes[key] = {"unit": uid, "kind": "declaration", "data": declaration}
        number = 0

        def visit(value, path, env, parent):
            nonlocal number
            if isinstance(value, list):
                return [visit(x, _child(path, i), env, parent) for i, x in enumerate(value)]
            if not isinstance(value, dict):
                return value
            kind = value.get("kind")
            if not kind:
                return {k: visit(x, _child(path, k), env, parent) for k, x in value.items()}
            key = f"{uid}.n{number}"
            number += 1
            locations[key] = path
            expression_at[path] = key
            if kind == "scope":
                env = {**env, **{name: declaration_at[_child(path + "/bindings", name)]
                                 for name in value["bindings"]}}
            elif kind == "quantify":
                env = {**env, value["variable"]["name"]: declaration_at[path + "/variable"]}
            self.nodes[key] = {"unit": uid, "kind": kind, "data": value, "env": env, "children": []}
            if parent is not None:
                self.nodes[parent]["children"].append(key)
            else:
                self.roots[uid] = key
            annotated = {k: visit(x, _child(path, k), env, key) for k, x in value.items()}
            annotated["node"] = key
            if kind == "ref":
                annotated["declaration"] = ref_at[path]
            return annotated

        tree = visit(unit["requirement"], "/requirement", {}, None)
        evidence = []
        for i, item in enumerate(unit["evidence"]):
            key = f"{uid}.e{i}"
            locations[key] = f"/evidence/{i}"
            self.nodes[key] = {"unit": uid, "kind": "evidence", "data": item}
            evidence.append({**item, "source": key})
        self.units[uid] = {"section_id": entry["section_id"], "unit_pointer": entry["unit_pointer"],
                           "unit": unit, "norm_bindings": entry["norm_bindings"], "locations": locations}
        self.prompt.append({"id": uid, "section_id": entry["section_id"],
                            "unit": {**unit, "requirement": tree, "evidence": evidence},
                            "declarations": declarations,
                            "candidates": [expression_at[c["path"]] for c in entry["candidates"]],
                            "norm_bindings": entry["norm_bindings"]})

    def below(self, node, ancestor):
        a, b = self.nodes[node], self.nodes[ancestor]
        if a["unit"] != b["unit"]:
            return False
        paths = self.units[a["unit"]]["locations"]
        return node == ancestor or paths[node].startswith(paths[ancestor] + "/")

    def check_bindings(self, bindings, vocab):
        sorts, value_sorts = {}, {}
        for b in bindings:
            node = self.nodes.get(b["node"])
            require(node and node["kind"] != "evidence" and (b["symbol"] in vocab.symbols or b["symbol"] in SORTS), "bindings",
                    f"unknown node or symbol in {b}")
            symbol = vocab.symbols.get(b["symbol"])
            if symbol and symbol["kind"] in {"constructor", "function", "external"}:
                value_sorts.setdefault(b["node"], set()).add(symbol["result"])
            if node["kind"] == "declaration" and b["symbol"] in vocab.sorts:
                previous = sorts.setdefault(b["node"], b["symbol"])
                require(previous == b["symbol"], b["node"], "conflicting declaration sorts")
        for b in bindings:
            symbol = vocab.symbols.get(b["symbol"])
            params = {p["name"]: p["sort"] for p in symbol["params"]} if symbol else {}
            seen = set()
            for role in b["roles"]:
                name, key = role["role"], role["node"]
                require(name in params and name not in seen, b["node"], f"unknown or duplicate role {name}")
                seen.add(name)
                node = self.nodes.get(key)
                require(node and node["kind"] != "evidence" and node["unit"] == self.nodes[b["node"]]["unit"], b["node"],
                        f"unknown or foreign role source {key}")
                decl = node["env"][node["data"]["name"]] if node["kind"] == "ref" else key
                if decl in sorts:
                    require(sorts[decl] == params[name], b["node"], f"sort mismatch for role {name}")
                if key in value_sorts:
                    require(params[name] in value_sorts[key], b["node"], f"expression sort mismatch for role {name}")
                owner_env = self.nodes[b["node"]].get("env")
                if node["kind"] in {"declaration", "ref"} and owner_env is not None:
                    require(decl in owner_env.values(), b["node"], "role outside scope")
        return sorts
