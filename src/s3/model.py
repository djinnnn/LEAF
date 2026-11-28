"""Assemble the S3 delivery and compute target-scoped readiness under C4."""

from collections import defaultdict

from .model_format import VERSION
from .model_terms import Vocabulary, check_rule, closure, require, unique
from .requirements import check_requirement, operators


# These describe the supplied plan's quantification, not the verification backend.
METHODS = {"invariant": {"State"}, "transition_check": {"Transition"},
           "ltl": {"State", "Transition", "Path"}, "reachability": {"Capability"},
           "branching_time": {"State", "Transition", "Path", "Capability"}, "policy_check": {"Policy"}}


def assemble_model(document_id, sources, definitions, bindings, rules, requirements, base_notes,
                   requirement_notes=()):
    vocab = Vocabulary(definitions)
    sorts = sources.check_bindings(bindings, vocab)
    rule_map = unique(rules, "id", "rules")
    req_map = unique(requirements, "unit", "requirements")
    require(req_map.keys() == sources.units.keys(), "requirements",
            f"expected exactly the accepted units; difference {sorted(req_map.keys() ^ sources.units.keys())}")
    groups = [set(vocab.symbols), set(rule_map), set(req_map)]
    targets = set.union(*groups)
    require(len(targets) == sum(map(len, groups)), "model", "definition, rule and unit identifiers overlap")

    dependencies = {k: set(v) for k, v in vocab.dependencies.items()}
    gaps = defaultdict(list, {k: list(v) for k, v in vocab.missing.items()})
    assumptions, needs, closed = defaultdict(list), defaultdict(list), defaultdict(set)
    writers = defaultdict(set)
    unknown_updates, unknown_events = set(), set()
    for rid, rule in rule_map.items():
        used, writes, missing = check_rule(rule, vocab)
        dependencies[rid] = used
        gaps[rid].extend(missing)
        require(all(k in sources.nodes for k in rule["basis"]), rid, "unknown source in basis")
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
    for uid, q in req_map.items():
        used, missing = check_requirement(q, sources, vocab, sorts)
        dependencies[uid] = used
        gaps[uid].extend(missing)

    def add_note(note):
        target, kind, value = note["target"], note["kind"], note["value"]
        require(target in targets, "notes", f"unknown target {target}")
        if kind == "depends_on":
            require(value in targets and value != target, target, f"invalid dependency {value}")
            require(target in req_map or value not in req_map, target,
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
        add_note(note)
    for uid in closed:
        require(assumptions[uid], uid, "closed-event claim needs an explicit scoped assumption")
    for uid in req_map:
        observed = closure(dependencies[uid], dependencies) & vocab.symbols.keys()
        for k in observed:
            if vocab.symbols[k]["kind"] == "event" and not writers[k] and k not in closed[uid]:
                gaps[uid].append(f"{k}: event boundary has no established producer")

    influences = {k: set(v) for k, v in dependencies.items()}
    for symbol, d in vocab.symbols.items():
        if d["kind"] in {"fact", "message"}:
            influences[symbol].update(writers[symbol] | unknown_updates)
        elif d["kind"] == "event":
            influences[symbol].update(writers[symbol] | unknown_events)
    # An independent scheduled step can postpone fulfillment forever. Without
    # a justified restriction on scheduling, path checks see the whole rule set.
    for uid, q in req_map.items():
        kinds = {kind for c in q["phi"] for kind in c["kinds"]}
        if "Path" in kinds or q["over"] == "complete_paths":
            influences[uid].update(rule_map)
        if "Capability" in kinds:
            influences[uid].update(unknown_updates | unknown_events)

    def nonempty(mapping):
        return {k: sorted(set(values)) for k, values in mapping.items() if values}

    return {"schema_version": VERSION, "document_id": document_id, "sources": sources.units,
            "B": {"definitions": definitions, "rules": base_rules}, "bindings": bindings,
            "C": [{"T": sources.roots[uid], **req_map[uid]} for uid in sources.units],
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
        relevant = closure([uid], model["dependencies"])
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
        targets.append({"unit": uid, "modeling_ready": not gaps, "verification_ready": not gaps and not missing,
                        "dependencies": sorted(relevant - {uid}), "assumptions": assumptions, "gaps": gaps,
                        "missing_verification_inputs": missing, "plan": plan})
    return {"section_status": intake["section_status"], "targets": targets}
