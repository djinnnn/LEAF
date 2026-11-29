"""Address the indexed S2 trees without asking a generator to reproduce them."""

import json

from .model_terms import require, unique
from .requirements import operators, variables
from .model_format import SORTS
from .semantic_structure import _child


class Sources:
    def __init__(self, indexed_units):
        self.units = {}
        self.prompt = []
        self.nodes = {}
        self.roots = {}
        self.required = set()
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

        def visit(value, path, parent):
            nonlocal number
            if isinstance(value, list):
                return [visit(x, _child(path, i), parent) for i, x in enumerate(value)]
            if not isinstance(value, dict):
                return value
            kind = value.get("kind")
            if not kind:
                return {k: visit(x, _child(path, k), parent) for k, x in value.items()}
            key = f"{uid}.n{number}"
            number += 1
            locations[key] = path
            expression_at[path] = key
            env = {name: declaration_at[decl] for name, decl in entry["scopes"][path].items()}
            self.nodes[key] = {"unit": uid, "kind": kind, "data": value, "env": env,
                               "parent": parent, "children": []}
            if parent is not None:
                self.nodes[parent]["children"].append(key)
            else:
                self.roots[uid] = key
            annotated = {k: visit(x, _child(path, k), key) for k, x in value.items()}
            annotated["node"] = key
            if kind == "ref":
                annotated["declaration"] = ref_at[path]
                self.nodes[key]["declaration"] = ref_at[path]
            return annotated

        tree = visit(unit["requirement"], "/requirement", None)
        evidence = []
        for i, item in enumerate(unit["evidence"]):
            key = f"{uid}.e{i}"
            locations[key] = f"/evidence/{i}"
            self.nodes[key] = {"unit": uid, "kind": "evidence", "data": item}
            evidence.append({**item, "source": key})
        self.units[uid] = {"section_id": entry["section_id"], "unit_pointer": entry["unit_pointer"],
                           "unit": unit, "norm_bindings": entry["norm_bindings"], "locations": locations}
        candidates = [expression_at[c["path"]] for c in entry["candidates"]]
        self.required.update((*declarations, *candidates))
        self.prompt.append({"id": uid, "section_id": entry["section_id"],
                            "unit": {**unit, "requirement": tree, "evidence": evidence},
                            "declarations": declarations,
                            "candidates": candidates,
                            "norm_bindings": entry["norm_bindings"]})

    def below(self, node, ancestor):
        a, b = self.nodes[node], self.nodes[ancestor]
        if a["unit"] != b["unit"]:
            return False
        paths = self.units[a["unit"]]["locations"]
        return node == ancestor or paths[node].startswith(paths[ancestor] + "/")

    def check_bindings(self, bindings, vocab):
        self.vocab = vocab
        self.bindings, self.uses = {}, {}
        self.binding_gaps = {}
        sorts, value_sorts = {}, {}
        for b in bindings:
            node = self.nodes.get(b["node"])
            require(node and node["kind"] != "evidence", b["node"], "unknown binding source")
            self.bindings.setdefault(b["node"], b)
            self.uses.setdefault(b["node"], []).append(b)
            if "gap" in b:
                self.binding_gaps[b["node"]] = b["gap"]
                continue
            if "inline" in b:
                require(node["kind"] != "declaration", b["node"], "a declaration needs a sort or gap")
                continue
            require(node and node["kind"] != "evidence" and (b["symbol"] in vocab.symbols or b["symbol"] in SORTS), "bindings",
                    f"unknown node or symbol in {b}")
            symbol = vocab.symbols.get(b["symbol"])
            require(node["kind"] == "declaration" or (symbol and symbol["kind"] != "sort"),
                    b["node"], "an expression needs a term, inline interpretation or gap")
            if symbol and symbol["kind"] in {"constructor", "function", "external"}:
                value_sorts.setdefault(b["node"], set()).add(symbol["result"])
            if node["kind"] == "declaration":
                require(b["symbol"] in vocab.sorts, b["node"], "declaration must bind a sort")
                previous = sorts.setdefault(b["node"], b["symbol"])
                require(previous == b["symbol"], b["node"], "conflicting declaration sorts")
        for b in bindings:
            if "symbol" not in b:
                continue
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
                if key in value_sorts and len(self.uses.get(key, ())) == 1:
                    require(params[name] in value_sorts[key], b["node"], f"expression sort mismatch for role {name}")
                owner_env = self.nodes[b["node"]].get("env")
                if node["kind"] in {"declaration", "ref"} and owner_env is not None:
                    require(decl in owner_env.values(), b["node"], "role outside scope")
                elif owner_env is not None and "env" in node:
                    # Role expressions below another binder may not escape that binder.
                    for name in node["env"]:
                        if node["env"][name] != owner_env.get(name):
                            require(not any(self.below(ref, key) and self.nodes[ref].get("declaration") == node["env"][name]
                                            for ref in self.nodes if self.nodes[ref]["kind"] == "ref"),
                                    b["node"], f"role captures {name} outside its scope")
            require(seen == params.keys(), b["node"], f"missing signature roles {sorted(params.keys() - seen)}")
        self.terms, self.sorts = {}, sorts
        for key in sorted(self.required | self.bindings.keys()):
            node = self.nodes[key]
            if key not in self.bindings and not self.literal(node):
                self.binding_gaps[key] = "missing C1 interpretation"
            if node["kind"] != "declaration" and key not in self.binding_gaps:
                options = self.resolve(key, set())
                for term in options:
                    env = {name: sorts[decl] for name, decl in node["env"].items() if decl in sorts}
                    unknowns = variables(term) - env.keys()
                    if unknowns and unknowns <= node["env"].keys():
                        self.binding_gaps[key] = f"unresolved sorts for {sorted(unknowns)}"
                    else:
                        vocab.infer(term, env, key, set(), event=True)
                if not options:
                    self.binding_gaps[key] = "a bound role lacks a usable C1 term"
        self.bound_events = {op for choices in self.terms.values() for term in choices
                             for op in operators(vocab.normal(term)) if vocab.symbols.get(op, {}).get("kind") == "event"}
        return sorts

    @staticmethod
    def literal(node):
        return node["kind"] == "value" and type(node["data"].get("value")) in (str, int, bool)

    def resolve(self, key, active):
        if key in self.terms:
            return self.terms[key]
        require(key not in active, key, "cyclic C1 role binding")
        node = self.nodes[key]
        if node["kind"] in {"ref", "declaration"}:
            return ["$" + node["data"]["name"]]
        options = []
        for binding in self.uses.get(key, [{}]):
            if "inline" in binding:
                options.append(binding["inline"])
            elif "symbol" in binding:
                roles = {r["role"]: r["node"] for r in binding["roles"]}
                args = []
                for param in self.vocab.symbols[binding["symbol"]]["params"]:
                    role = roles[param["name"]]
                    choices = self.resolve(role, active | {key})
                    if len(choices) > 1:
                        env = {n:self.sorts[d] for n,d in node["env"].items() if d in self.sorts}
                        choices = [x for x in choices if self.vocab.infer(x,env,role,set(),event=True) == param["sort"]]
                    if len(choices) != 1:
                        self.binding_gaps[key] = f"ambiguous or unresolved source for role {param['name']}"
                        break
                    args.append(choices[0])
                else:
                    options.append([binding["symbol"], *args])
            elif self.literal(node) and "gap" not in binding:
                value = node["data"]["value"]
                if not isinstance(value,str) or not value.startswith("$"):
                    options.append(value)
        self.terms[key] = options
        return options

    def agrees(self, node, actual, rename=None):
        actual = self.vocab.normal(actual)
        candidates = [actual]
        if isinstance(actual,list) and len(actual) == 2 and actual[0] in {"on","has"}:
            candidates.append(actual[1])
        return any(json.dumps(self.vocab.normal(t,rename)) == json.dumps(c)
                   for t in self.terms.get(node, ()) for c in candidates)

    def check_rule_uses(self, rule):
        """Check cited C1 meanings at the exact local role and argument binding."""
        gaps = []
        cited_emissions = set()
        parameters = {p["name"]: p["sort"] for p in rule["P"]}
        for use in rule["basis"]:
            key = use if isinstance(use, str) else use["node"]
            require(key in self.nodes, rule["id"], f"unknown source {key}")
            if isinstance(use, str):
                if key in self.terms:
                    names = set().union(*(variables(t) for t in self.terms[key]))
                    if names <= parameters.keys():
                        matches = [i for i,t in enumerate(rule["L"] or []) if self.agrees(key,t)]
                        if len(matches) == 1:
                            cited_emissions.add(matches[0])
                            continue
                    gaps.append(f"{key}: rule use needs a term location and object correspondence")
                continue
            try:
                self.check_location(rule, use, parameters)
            except (ValueError, KeyError, TypeError, IndexError) as exc:
                gaps.append(f"{key}: invalid rule use: {exc}")
                continue
            parts = use["location"].split("/")
            if len(parts) == 3 and parts[1] == "L":
                cited_emissions.add(int(parts[2]))
        for i,term in enumerate(rule["L"] or []):
            if i not in cited_emissions and term[0] in self.bound_events:
                gaps.append(f"L/{i}: event mapped by C1 needs a source and parameter correspondence")
        return gaps

    def check_location(self, rule, use, parameters):
        key = use["node"]
        tokens = use["location"].split("/")
        require(len(tokens) >= 2 and tokens[0] == "" and tokens[1] in {"M", "G", "L", "E"},
                key, "expected a rule term pointer")
        term = rule
        for token in tokens[1:]:
            if isinstance(term, list):
                require(token.isdecimal(), key, "invalid array index")
                term = term[int(token)]
            else:
                term = term[token]
        env = self.nodes[key].get("env", {})
        renames = {}
        for decl, item in unique(use["variables"], "declaration", key).items():
            name = item["parameter"]
            require(decl in env.values() and name in parameters and
                    self.bindings.get(decl, {}).get("symbol") == parameters[name],
                    key, "invalid source-to-rule variable binding")
            renames[self.nodes[decl]["data"]["name"]] = "$" + name
        options = [self.vocab.normal(t,renames) for t in self.terms.get(key,())
                   if variables(t) <= renames.keys()]
        require(options, key, "missing source/parameter correspondence")
        for expected in list(options):
            if not isinstance(expected,list) or len(expected) != 2:
                continue
            if ((len(tokens) == 3 and (tokens[1],expected[0]) in {("M","has"),("L","on")}) or
                (len(tokens) == 4 and tokens[1] == "E" and tokens[2] in {"consume","produce"} and expected[0] == "has")):
                options.append(expected[1])
        # A positive match of a keyed record establishes the value of each
        # non-key field in the prestate at exactly these keys.
        reads = {}
        for pattern in rule["M"] or []:
            name = pattern[0]
            d = self.vocab.symbols[name]
            if d["key"] is None:
                continue
            args = dict(zip((p["name"] for p in d["params"]), pattern[1:]))
            keys = [args[k] for k in d["key"]]
            for field, value in args.items():
                if field not in d["key"]:
                    reads[json.dumps(["get", name, field, *keys])] = value

        def matched(value):
            if not isinstance(value, list):
                return value
            if value[0] == "post":
                return value
            if value[0] == "pre":
                return matched(value[1])
            expression = [value[0], *(matched(x) for x in value[1:])]
            return reads.get(json.dumps(expression), expression)

        require(any(json.dumps(matched(expected)) == json.dumps(matched(self.vocab.normal(term))) for expected in options), key,
                f"term at {use['location']} differs from its C1 interpretation")
