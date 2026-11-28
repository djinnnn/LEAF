"""Validate a satisfaction plan interpreted over the original S2 logical tree."""

from .model_terms import application, require, unique
from .s2_input import OPERATOR_ARGUMENTS


STRUCTURAL = {"scope", "quantify", "op"}
UNARY = {"eventually", "always", "exists_path", "all_paths"}


def background_mode(criterion, observations):
    """Old deliveries may express membership directly. Other unexplained
    contexts need an explicit discriminant before they may filter executions."""
    if not criterion:
        return "unresolved"
    if "context" in criterion:
        return criterion["context"]
    term = criterion.get("test")
    if isinstance(term,list) and len(term) == 2 and term[0] == "obs":
        value = observations.get(term[1],{}).get("term")
        if isinstance(value,list) and value[0] == "has":
            return "applicability"
    return "unresolved"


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
        if not sources.agrees(obs["node"], obs["term"]):
            gaps.append(f"{obs['node']}: observation {key} has no equivalent C1 binding")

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
        if op == "all_paths":
            require(owner == sources.roots[uid], owner, "local all_paths changes the inherited quantifier scope")
        if op == "exists_path":
            require("Capability" in criteria[owner]["kinds"] or owner == sources.roots[uid],
                    owner, "local existential path quantification needs a capability criterion")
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
        path = sources.units[uid]["locations"][key]
        parent = info["parent"]
        background = bool(parent and sources.nodes[parent]["kind"] == "scope" and
                          path.startswith(sources.units[uid]["locations"][parent] + "/context/"))
        if background and background_mode(criterion, observations) == "unresolved":
            gaps.append(f"{key}: background applicability or defining fact is unresolved")
        if criterion and "context" in criterion:
            require(background,key,"context mode belongs to an immediate scope.context expression")
        if info["kind"] == "op" and info["data"]["name"] not in OPERATOR_ARGUMENTS:
            gaps.append(f"{key}: unknown inherited operator")
        children = set()
        if criterion is not None and criterion["test"] is not None:
            formula = criterion["test"]
            kinds = criterion["kinds"]
            require(kinds and len(kinds) == len(set(kinds)), key, "expected distinct criterion kinds")
            if "all_paths" in operators(formula):
                require(key == sources.roots[uid] and isinstance(formula,list) and formula[0] == "all_paths"
                        and all("all_paths" not in operators(arg) for arg in formula[1:]), key,
                        "local all_paths changes the inherited quantifier scope")
            if structural:
                require(inherited_body(formula), key, "a wrapper must preserve the original S2 body")
            require(test(formula, key, children) == "Bool", key, "criterion must return Bool")
            if not structural:
                require(operators(formula) & {"obs", "child"}, key, "criterion needs an observation or source child")
                # Interpretations using only child observations must implement the
                # meaning chosen by C1 for the enclosing atomic expression too.
                observed = observation_ids(formula)
                if observed and not children:
                    def substitute(term):
                        if not isinstance(term, list):
                            return term
                        if term[0] == "obs":
                            return observations[term[1]]["term"]
                        return [term[0], *(substitute(x) for x in term[1:])]
                    local = formula
                    while isinstance(local, list) and local[0] in UNARY:
                        local = local[1]
                    if not (isinstance(local,list) and local[0] in {"within","until"}) and not sources.agrees(key, substitute(local)):
                        gaps.append(f"{key}: compound observation lacks a C1-equivalent interpretation")
            if "Capability" in kinds and "exists_path" not in operators(formula):
                gaps.append(f"{key}: capability witness has no existential path criterion")
            elif "Capability" in kinds and "exists_path" in operators(formula):
                witnesses = [observations[i] for i in observation_ids(formula)]
                if witnesses and all(o["at"] in {"state","config","pre","post"} and
                                     isinstance(o["term"],list) and
                                     vocab.symbols.get(o["term"][0],{}).get("kind") == "external" for o in witnesses
                                     ) and "child" not in operators(formula):
                    gaps.append(f"{key}: external capability assertion needs a behavioral witness or its evidence")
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


def observation_ids(term):
    if not isinstance(term, list):
        return set()
    if term[0] == "obs":
        return {term[1]}
    return set().union(*(observation_ids(x) for x in term[1:]))


def anchor_context(sources, uid, norm):
    """Handles needed to interpret this norm in place. Sibling alternatives and
    sequencing remain coupled; independent conjuncts have separate readiness."""
    relevant = set()

    def include(key):
        if key in relevant:
            return
        relevant.add(key)
        for child in sources.nodes[key].get("children", ()):
            include(child)

    def descend(key):
        if key == norm:
            include(key)
            return
        relevant.add(key)
        info = sources.nodes[key]
        child = next(c for c in info["children"] if sources.below(norm, c))
        for other in info["children"]:
            if other == child:
                continue
            op = info["data"].get("name")
            if info["kind"] in {"scope", "quantify"} or op != "all":
                include(other)
        descend(child)

    descend(sources.roots[uid])
    for key in tuple(relevant):
        relevant.update(sources.nodes[key].get("env", {}).values())
    return relevant


def variables(term):
    if isinstance(term, list):
        return set().union(*(variables(x) for x in term[1:]))
    return {term[1:]} if isinstance(term, str) and term.startswith("$") else set()


def operators(term):
    if not isinstance(term, list):
        return set()
    return {term[0]}.union(*(operators(x) for x in term[1:]))
