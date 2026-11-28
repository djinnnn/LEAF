"""Assemble the S3 delivery and compute target-scoped readiness under C4."""

from collections import defaultdict

from .model_format import VERSION
from .model_terms import Vocabulary, check_rule, closure, require, unique
from .requirements import anchor_context, check_requirement, observation_ids, operators


# These describe the supplied plan's quantification, not the verification backend.
METHODS = {"invariant": {"State"}, "transition_check": {"Transition"},
           "ltl": {"State", "Transition", "Path"}, "reachability": {"Capability"},
           "branching_time": {"State", "Transition", "Path", "Capability"}, "policy_check": {"Policy"}}


def assemble_model(document_id, sources, definitions, bindings, rules, requirements, base_notes,
                   requirement_notes=(), *, checked_rules=None):
    if checked_rules is None:
        vocab = Vocabulary(definitions)
        sorts = sources.check_bindings(bindings, vocab)
    else:
        vocab = sources.vocab
        sorts = {b["node"]: b["symbol"] for b in bindings if "symbol" in b and
                 sources.nodes[b["node"]]["kind"] == "declaration"}
    rule_map = unique(rules, "id", "rules")
    req_map = unique(requirements, "unit", "requirements")
    require(req_map.keys() == sources.units.keys(), "requirements",
            f"expected exactly the accepted units; difference {sorted(req_map.keys() ^ sources.units.keys())}")
    groups = [set(vocab.symbols), set(rule_map), set(req_map), set(sources.nodes)]
    targets = set.union(*groups)
    require(len(targets) == sum(map(len, groups)), "model", "definition, rule and unit identifiers overlap")

    dependencies = {k: set(v) for k, v in vocab.dependencies.items()}
    gaps = defaultdict(list, {k: list(v) for k, v in vocab.missing.items()})
    for node, reason in sources.binding_gaps.items():
        gaps[node].append(reason)
    for node in sources.nodes:
        dependencies[node] = set()
    for key, terms in sources.terms.items():
        if key not in sources.binding_gaps:
            env = {v: sorts[d] for v,d in sources.nodes[key]["env"].items() if d in sorts}
            for term in terms:
                vocab.infer(term, env, key, dependencies[key], event=True)
    assumptions, needs, closed = defaultdict(list), defaultdict(list), defaultdict(set)
    writers = defaultdict(set)
    unknown_updates, unknown_events = set(), set()
    for rid, rule in rule_map.items():
        if checked_rules is None:
            used, writes, missing = check_rule(rule, vocab)
            missing += sources.check_rule_uses(rule)
        else:
            used, writes, missing = checked_rules[rid]
        dependencies[rid] = used
        gaps[rid].extend(missing)
        for parameter in rule["P"]:
            source = parameter["source"]
            if source in {"input", "fresh"}:
                needs[rid].append(f"{source}:{rid}.{parameter['name']}")
        for symbol in writes:
            writers[symbol].add(rid)
        if rule["E"] is None:
            unknown_updates.add(rid)
        if rule["L"] is None:
            unknown_events.add(rid)
    anchors = {}
    for uid, q in req_map.items():
        used, missing = check_requirement(q, sources, vocab, sorts)
        locations = sources.units[uid]["locations"]
        dependencies[uid] = set()
        for obs in q["beta"]:
            key = obs["node"]
            env = {v: sorts[d] for v, d in sources.nodes[key]["env"].items() if d in sorts}
            vocab.infer(obs["term"], env, key, dependencies[key], event=obs["at"] == "event")
        by_id = {o["id"]: o["node"] for o in q["beta"]}
        for criterion in q["phi"]:
            key = criterion["node"]
            dependencies[key].update(by_id[i] for i in observation_ids(criterion["test"]) if by_id[i] != key)
        for key in locations:
            if key in sorts and sorts[key] in vocab.symbols:
                dependencies[key].add(sorts[key])
        for problem in missing:
            owner = problem.split(":", 1)[0]
            gaps[owner if owner in locations else uid].append(problem)
        by_path = {path: key for key, path in locations.items()}
        anchors[uid] = []
        for b in sources.units[uid]["norm_bindings"]:
            key = by_path[b["norm_pointer"]]
            anchors[uid].append({"anchor": b["anchor"]["id"], "strength": b["anchor"]["keyword"],
                                 "norm": key, "context": sorted(anchor_context(sources, uid, key))})

    def add_note(note):
        target, kind, value = note["target"], note["kind"], note["value"]
        require(target in targets, "notes", f"unknown target {target}")
        if kind == "depends_on":
            require(value in targets and value != target, target, f"invalid dependency {value}")
            require(target in req_map or target in sources.nodes or value not in req_map.keys() | sources.nodes.keys(), target,
                    "a base-model element cannot depend on a normative requirement")
            dependencies[target].add(value)
        elif kind == "closed_event":
            require(target in req_map and vocab.symbols.get(value, {}).get("kind") == "event"
                    and not writers[value], target, f"invalid closed-event claim for {value}")
            closed[target].add(value)
        else:
            {"assumption": assumptions, "gap": gaps, "verification_input": needs}[kind][target].append(value)

    for note in base_notes:
        add_note(note)
    for name, d in vocab.symbols.items():
        if d["kind"] == "external" and not needs[name] and not gaps[name]:
            needs[name].append(f"implementation or evidence for {name}")
    for rid, r in rule_map.items():
        require(r["basis"] or assumptions[rid] or gaps[rid], rid, "rule has no source or modeling basis")
    # Executability only uses semantic prerequisites. Interference changes the scope of
    # a conclusion. Normative observations cannot disable an executable protocol step.
    base_rules = []
    for r in rules:
        blockers = {k: sorted(set(gaps[k])) for k in sorted(closure([r["id"]], dependencies)) if gaps[k]}
        base_rules.append({**r, "executable": not blockers, "execution_gaps": blockers})

    for note in requirement_notes:
        require(note["kind"] not in {"depends_on", "closed_event"} or
                note["target"] in req_map.keys() | sources.nodes.keys(), "C3 notes",
                "normative dependencies cannot change a base rule")
        add_note(note)
    for uid in closed:
        require(assumptions[uid], uid, "closed-event claim needs an explicit scoped assumption")
    for uid in req_map:
        for obs in req_map[uid]["beta"]:
            key = obs["node"]
            for k in closure(dependencies[key], dependencies) & vocab.symbols.keys():
                if vocab.symbols[k]["kind"] == "event" and not writers[k] and k not in closed[uid]:
                    gaps[key].append(f"{k}: event boundary has no established producer")

    influences = {k: set(v) for k, v in dependencies.items()}
    for symbol, d in vocab.symbols.items():
        if d["kind"] in {"fact", "message"}:
            influences[symbol].update(writers[symbol] | unknown_updates)
        elif d["kind"] == "event":
            influences[symbol].update(writers[symbol] | unknown_events)
    # An independent scheduled step can postpone fulfillment forever. Without
    # a justified restriction on scheduling, path checks see the whole rule set.
    for uid, q in req_map.items():
        if q["over"] == "complete_paths":
            influences[uid].update(rule_map)
        for criterion in q["phi"]:
            if "Path" in criterion["kinds"]:
                influences[criterion["node"]].update(rule_map)
            if "Capability" in criterion["kinds"]:
                influences[criterion["node"]].update(unknown_updates | unknown_events)

    def nonempty(mapping):
        return {k: sorted(set(values)) for k, values in mapping.items() if values}

    return {"schema_version": VERSION, "document_id": document_id, "sources": sources.units,
            "B": {"definitions": definitions, "rules": base_rules}, "bindings": bindings,
            "C": [{"T": sources.roots[uid], **req_map[uid], "anchors": anchors[uid]} for uid in sources.units],
            "assumptions": nonempty(assumptions), "gaps": nonempty(gaps),
            "dependencies": nonempty(influences), "verification_inputs": nonempty(needs),
            "closed_events": nonempty(closed)}


def assess_readiness(model, intake, verification=None):
    """C4. Optional supplied plans are keyed by unit; evidence references stay with S4."""
    verification = {} if verification is None else verification
    require(isinstance(verification, dict) and verification.keys() <= model["sources"].keys(),
            "verification", "expected a plan map keyed by accepted unit id")
    targets = []
    for q in model["C"]:
        uid = q["unit"]
        relevant = closure([uid, *model["sources"][uid]["locations"]], model["dependencies"])
        kinds = sorted({kind for c in q["phi"] for kind in c["kinds"]})
        gaps = {k: model["gaps"][k] for k in sorted(relevant) if k in model["gaps"]}
        assumptions = {k: model["assumptions"][k] for k in sorted(relevant) if k in model["assumptions"]}
        requested = {v for k in relevant for v in model["verification_inputs"].get(k, [])}
        plan = verification.get(uid, {})
        require(isinstance(plan, dict), uid, "expected a verification plan object")
        inputs, methods = plan.get("inputs", {}), plan.get("methods", [])
        require(isinstance(inputs, dict) and all(isinstance(v, str) and v.strip() for v in inputs.values())
                and isinstance(methods, list) and all(isinstance(m, str) and m in METHODS for m in methods),
                uid, "expected named input references and known method classes")
        missing = sorted(requested - inputs.keys())
        if not isinstance(plan.get("scenario"), str) or not plan["scenario"].strip():
            missing.append("concrete scenario or configuration")
        covers = set().union(*(METHODS[m] for m in methods))
        ops = set().union(*(operators(c["test"]) for c in q["phi"] if c["test"] is not None))
        if q["over"] == "complete_paths":
            ops.add("all_paths")
        if not methods or not set(kinds) <= covers:
            missing.append(f"check method covering {', '.join(kinds)}")
        if {"all_paths", "exists_path"} <= ops and "branching_time" not in methods:
            missing.append("plan for combined universal and existential path quantification")
        elif "exists_path" in ops and not {"reachability", "branching_time"}.intersection(methods):
            missing.append("existential execution witness method")
        elif "all_paths" in ops and not {"ltl", "branching_time"}.intersection(methods):
            missing.append("universal path method")
        anchor_rows = []
        for anchor in q["anchors"]:
            related = closure([uid, *anchor["context"]], model["dependencies"])
            blockers = {k: gaps[k] for k in sorted(related & gaps.keys())}
            criteria = []
            for c in q["phi"]:
                if c["node"] in anchor["context"]:
                    local = closure([uid, c["node"]], model["dependencies"])
                    local_gaps = sorted(local & gaps.keys())
                    criteria.append({"node": c["node"], "locally_ready": not local_gaps, "local_gaps": local_gaps})
            anchor_rows.append({"anchor": anchor["anchor"], "norm": anchor["norm"], "strength": anchor["strength"],
                                "modeling_ready": not blockers, "gaps": blockers, "criteria": criteria})
        targets.append({"unit": uid, "modeling_ready": not gaps, "verification_ready": False,
                        "verification_status": "awaiting_s4" if not gaps and not missing else "incomplete",
                        "verification_conditions_declared": not missing, "anchors": anchor_rows,
                        "dependencies": sorted(relevant - {uid}), "assumptions": assumptions, "gaps": gaps,
                        "missing_verification_inputs": missing, "plan": plan})
    return {"section_status": intake["section_status"], "targets": targets}
