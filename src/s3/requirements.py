"""Validate a satisfaction plan interpreted over the original S2 logical tree."""

from .model_terms import application, require, unique


STRUCTURAL = {"scope", "quantify", "op"}
UNARY = {"eventually", "always", "exists_path", "all_paths"}


def check_requirement(q, sources, vocab, sorts):
    uid = q["unit"]
    observations = unique(q["beta"], "id", uid + "/beta")
    criteria = unique(q["phi"], "node", uid + "/phi")
    used, gaps, types, visited = set(), [], {}, set()
    if q["over"] == "unresolved":
        gaps.append(f"{uid}: whole-requirement evaluation domain is unresolved")
    for row in [*observations.values(), *criteria.values()]:
        key = row["node"]
        info = sources.nodes.get(key)
        require(info and info["unit"] == uid and "env" in info, uid, f"unknown expression {key}")

    for key, obs in observations.items():
        info = sources.nodes[obs["node"]]
        env = {var: sorts[decl] for var, decl in info["env"].items() if decl in sorts}
        types[key] = vocab.infer(obs["term"], env, f"{uid}/beta/{key}", used, event=obs["at"] == "event")

    def test(term, owner, children):
        if type(term) in (bool, int, str):
            return {bool: "Bool", int: "Int", str: "String"}[type(term)]
        op, args = application(term, owner)
        if op == "body" and not args:
            require(sources.nodes[owner]["kind"] in STRUCTURAL, owner, "body needs an inherited operator")
            return "Bool"
        if op == "obs" and len(args) == 1 and isinstance(args[0], str):
            obs = observations.get(args[0])
            require(obs and sources.below(obs["node"], owner), owner, f"observation outside subtree {args[0]}")
            # A child under a new binder must be evaluated where that binder is active.
            local = sources.nodes[obs["node"]]["env"]
            env = sources.nodes[owner]["env"]
            for var in variables(obs["term"]):
                require(env.get(var) == local[var], owner, f"observation captures an out-of-scope variable {var}")
            return types[args[0]]
        if op == "child" and len(args) == 1 and isinstance(args[0], str):
            require(args[0] in sources.nodes[owner]["children"], owner, "child must be a direct source argument")
            children.add(args[0])
            return "Bool"
        if op == "within" and len(args) == 3:
            require(type(args[0]) is int and args[0] >= 0, owner, "invalid time window")
            require(test(args[1], owner, children) == "Int", owner, "clock must be an integer observation")
            require(test(args[2], owner, children) == "Bool", owner, "window needs a predicate")
            return "Bool"
        types_ = [test(x, owner, children) for x in args]
        if op in UNARY | {"not"} and types_ == ["Bool"]:
            return "Bool"
        if op in {"and", "or"} and types_ and set(types_) == {"Bool"}:
            return "Bool"
        if op == "until" and types_ == ["Bool", "Bool"]:
            return "Bool"
        if op == "eq" and len(types_) == 2 and types_[0] == types_[1]:
            return "Bool"
        if op in {"lt", "le", "gt", "ge"} and types_ == ["Int", "Int"]:
            return "Bool"
        raise ValueError(f"{owner}: invalid satisfaction operator or operand types {op}{types_}")

    def inherited_body(term):
        op, args = application(term, uid)
        if op in UNARY and len(args) == 1:
            return inherited_body(args[0])
        if op == "within" and len(args) == 3:
            return inherited_body(args[2])
        return term == ["body"]

    def visit(key):
        visited.add(key)
        info, criterion = sources.nodes[key], criteria.get(key)
        structural = info["kind"] in STRUCTURAL
        children = set()
        if criterion is not None and criterion["test"] is not None:
            formula = criterion["test"]
            kinds = criterion["kinds"]
            require(kinds and len(kinds) == len(set(kinds)), key, "expected distinct criterion kinds")
            if structural:
                require(inherited_body(formula), key, "a wrapper must preserve the original S2 body")
            require(test(formula, key, children) == "Bool", key, "criterion must return Bool")
            if not structural:
                require(operators(formula) & {"obs", "child"}, key, "criterion needs an observation or source child")
            if "Capability" in kinds and "exists_path" not in operators(formula):
                gaps.append(f"{key}: capability witness has no existential path criterion")
        elif criterion is not None or not structural:
            gaps.append(f"{key}: missing satisfaction criterion")
        if structural:
            children.update(info["children"])
        else:
            for child in info["children"]:
                if child not in children and contains_structure(child):
                    gaps.append(f"{key}: nested S2 structure at {child} needs a child interpretation")
        for child in sorted(children):
            visit(child)

    def contains_structure(key):
        node = sources.nodes[key]
        return node["kind"] in STRUCTURAL or any(contains_structure(c) for c in node["children"])

    visit(sources.roots[uid])
    require(not (criteria.keys() - visited), uid, f"unreachable local criteria {sorted(criteria.keys() - visited)}")
    for decl in sources.units[uid]["locations"]:
        if sources.nodes[decl]["kind"] == "declaration":
            if decl not in sorts:
                gaps.append(f"{decl}: missing declaration sort")
            elif sorts[decl] in vocab.symbols:
                used.add(sorts[decl])
    return used, gaps


def variables(term):
    if isinstance(term, list):
        return set().union(*(variables(x) for x in term[1:]))
    return {term[1:]} if isinstance(term, str) and term.startswith("$") else set()


def operators(term):
    if not isinstance(term, list):
        return set()
    return {term[0]}.union(*(operators(x) for x in term[1:]))
