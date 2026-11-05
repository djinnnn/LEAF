"""Source accounting, finite-contract connectivity and transition replay checks.

These checks establish consistency with the supplied S2 and contracts, not that
the authored contracts are entailed by natural-language RFC text.
"""
from itertools import combinations, product

from constraint_composition import reads, possible
from executable_contracts import canonical, sha
from structured_input import expression
from satisfaction_semantics import interpretation, boundary_constraint, constraints


def check_lowering(ir, contracts):
    from executable_composition import Lowerer, actions, check_substitution

    packet = ir["source_input"]
    interpreter = Lowerer(packet, contracts)
    nodes = {(n["unit_id"], n["path"]): n for n in packet["nodes"]}
    by_id = {n["id"]: n for n in packet["nodes"]}
    units = {u["semantic_unit_id"]: u for u in packet["units"]}
    operations = {o["id"]: o for o in ir["operations"]}
    contexts = {d["id"]: d for d in ir["obligations"]}
    errors, coverage, used = [], [], set()

    def error(kind, **details):
        errors.append({"kind": kind, **details})

    def task(node, path, context, mode="duty"):
        uid = context["source"]["unit_id"]
        if node["kind"] == "call":
            matches = [o for o in ir["operation_occurrences"] if o["context"] == context["id"]
                       and o["source"]["unit_id"] == uid and o["source"]["path"] == path]
            if len(matches) != 1:
                raise ValueError("missing or ambiguous operation occurrence")
            occurrence = matches[0]
            if occurrence["mode"] != mode:
                raise ValueError("constraint occurrence changed into positive behavior or vice versa")
            used.add(occurrence["id"])
            return {"action": occurrence["operation"]}, []
        name, args = node["name"], node["args"]
        if name in {"all", "any"}:
            children, gates = [], []
            for i, child in enumerate(args["items"]):
                part, nested = task(child, f"{path}/args/items/{i}", context)
                children.append(part)
                if name == "any":
                    for gate in nested:
                        gate["branch_witnesses"].append(sorted(actions(part)))
                gates.extend(nested)
            return {name: children}, gates
        if name == "only_after":
            action, _ = task(args["body"], path + "/args/body", context, "permitted")
            row = nodes[uid, path]
            env = {name: context["substitution"][binding] for name, binding in row["environment"].items()}
            gate = {"operation": action["action"], "duty": context["id"], "branch_witnesses": [],
                    "condition": interpreter.expr(args["event"], env, units[uid], path + "/args/event"),
                    "source": interpreter.source(units[uid], path),
                    "condition_source": interpreter.source(units[uid], path + "/args/event")}
            return {"constraint": True}, [gate]
        raise ValueError("unaccounted source task")

    expected_gates = []
    for uid in ir["profile"]["unit_ids"]:
        blockers = [b for b in ir["blockers"] if b.get("unit_id") == uid or
                    any(s["unit_id"] == uid for s in b.get("sources", []))]
        local = [d for d in contexts.values() if d["source"]["unit_id"] == uid]
        norms = [n for n in packet["nodes"] if n["unit_id"] == uid and n.get("name") == "norm"]
        coverage.append({"unit_id": uid, "status": "unresolved" if blockers else "accounted",
                         "norm_paths": [n["path"] for n in norms],
                         "instances": [d["id"] for d in local], "unresolved": blockers})
        if blockers and not local:
            continue
        for norm in norms:
            ancestors = [by_id[n] for n in norm["ancestors"]]
            declarations = [b for b in packet["bindings"] if b["unit_id"] == uid and any(
                b["path"] == a["path"] + "/variable" or
                b["path"].startswith(a["path"] + "/bindings/") for a in ancestors)]
            expected = {canonical(dict(zip([b["id"] for b in declarations], values)))
                        for values in product(*(contracts.domain(b["concept"]) for b in declarations))}
            instances = [d for d in local if d["source"]["path"] == norm["path"]]
            if {canonical(d["substitution"]) for d in instances} != expected or len(instances) != len(expected):
                error("instance_coverage", unit_id=uid, path=norm["path"])
            for context in instances:
                try:
                    check_substitution(packet, contracts, context["substitution"])
                    guards, sources = [], []
                    for ancestor in ancestors:
                        ast = expression(packet, ancestor["id"])
                        paths = []
                        if ast["kind"] == "scope":
                            paths = [ancestor["path"] + f"/context/{i}" for i in range(len(ast["context"]))]
                        elif ast["kind"] == "quantify":
                            paths = [ancestor["path"] + "/restriction"]
                        elif ast.get("name") == "when":
                            paths = [ancestor["path"] + "/args/condition"]
                        for path in paths:
                            row = nodes[uid, path]
                            env = {name: context["substitution"][b] for name, b in row["environment"].items()}
                            guards.append(interpreter.expr(expression(packet, row["id"]), env, units[uid], path))
                            sources.append(interpreter.source(units[uid], path))
                    if context["activation"] != {"all": guards} or context["activation_sources"] != sources:
                        error("activation_changed", context=context["id"])
                    decision = interpretation(ir["profile"], uid, norm["path"])
                    mode = "duty" if decision["kind"] == "trace" else "realization"
                    expected_task, gates = task(expression(packet, norm["id"])["args"]["body"],
                                                norm["path"] + "/args/body", context, mode)
                    expected_gates.extend(gates)
                    if context["task"] != expected_task:
                        error("task_or_choice_changed", context=context["id"])
                    env = {name: context["substitution"][b] for name, b in norm["environment"].items()}
                    boundary = boundary_constraint(interpreter, units[uid], expression(packet, norm["id"]),
                                                   norm["path"], env, guards, sources, decision)
                    if context["satisfaction"] != decision or context["constraint"] != boundary:
                        error("satisfaction_interpretation_changed", context=context["id"])
                    expected_kind = ("boundary_context" if boundary is not None else
                                     "duty" if actions(expected_task) else "constraint_context")
                    interruption = "not_applicable" if boundary is not None else "retain_until_explicit_discharge"
                    if context["kind"] != expected_kind or context["interruption"] != interruption:
                        error("obligation_semantics_changed", context=context["id"])
                    if context["modality"] != units[uid]["provenance"]["normative_keyword"].replace("_", " "):
                        error("modality_changed", context=context["id"])
                except (KeyError, ValueError, TypeError) as exc:
                    error("unaccounted_expression", context=context["id"], reason=str(exc))
    if sorted(map(canonical, expected_gates)) != sorted(map(canonical, ir["temporal_constraints"])):
        error("temporal_constraints_changed")

    for occurrence in ir["operation_occurrences"]:
        try:
            context = contexts[occurrence["context"]]
            uid, path = occurrence["source"]["unit_id"], occurrence["source"]["path"]
            row = nodes[uid, path]
            if (occurrence["source"] != interpreter.source(units[uid], path)
                    or occurrence["substitution"] != context["substitution"]
                    or occurrence["activation"] != context["activation"]):
                error("occurrence_scope_changed", occurrence=occurrence["id"])
            env = {name: context["substitution"][b] for name, b in row["environment"].items()}
            definition, arguments = interpreter.call(expression(packet, row["id"]), env, units[uid], path)
            op = operations[occurrence["operation"]]
            if (op["id"] != "op-" + sha([definition["id"], arguments])[:20]
                    or op["contract"] != definition["id"]
                    or arguments != occurrence["arguments"] or arguments != op["arguments"]):
                error("object_correspondence_changed", occurrence=occurrence["id"])
            if occurrence["id"] not in used:
                error("unsupported_operation_occurrence", occurrence=occurrence["id"])
            effects = contracts.effects(definition, arguments)
            if (any(op[k] != effects[k] for k in effects)
                    or op["guard"] != contracts.boolean(definition["guard"], arguments)
                    or op["capability"] != definition.get("constraint_capability", False)
                    or op["realization_capability"] != definition.get("realization_capability", False)
                    or op["effect_basis"] != {"contract": definition["id"], "evidence": definition["evidence"],
                                             "assumption_ids": definition["assumption_ids"]}):
                error("operation_contract_changed", operation=op["id"])
        except (KeyError, ValueError, TypeError) as exc:
            error("unaccounted_operation", occurrence=occurrence["id"], reason=str(exc))
    for op in operations.values():
        own = [o for o in ir["operation_occurrences"] if o["operation"] == op["id"]]
        if not own or {canonical(o["source"]) for o in own} != set(map(canonical, op["sources"])):
            error("operation_source_missing", operation=op["id"])
        expected_enablement = {
            "pending_requirements": sorted({o["context"] for o in own if o["mode"] == "duty"}),
            "contract_capabilities": sorted({o["context"] for o in own if o["mode"] == "permitted"})
            if op["capability"] else [],
            "realization_contexts": sorted({o["context"] for o in own if o["mode"] == "realization"})
            if op["realization_capability"] else []}
        if op["enablement"] != expected_enablement:
            error("behavior_basis_changed", operation=op["id"])
        if op["temporal_guards"] != [g for g in ir["temporal_constraints"] if g["operation"] == op["id"]]:
            error("scoped_guard_dropped", operation=op["id"])
    if len(contexts) != len(ir["obligations"]):
        error("duplicate_requirement_instance")
    if ir["requirement_instances"] != ir["obligations"]:
        error("requirement_accounting_changed")
    if ir["semantic_constraints"] != constraints(ir):
        error("satisfaction_constraints_changed")
    for context in contexts.values():
        source = context["source"]
        row = nodes.get((source["unit_id"], source["path"]), {})
        if row.get("name") != "norm" or source["unit_id"] not in ir["profile"]["unit_ids"]:
            error("unsupported_requirement_instance", context=context["id"])
    return {"status": "failed" if errors else "accounted_with_gaps" if ir["blockers"] else "pass",
            "requirements": coverage, "errors": errors,
            "boundary": "Source structure and explicit contract consistency, not textual entailment."}


def check_connections(ir, proposal=None):
    selected = set(ir["profile"]["unit_ids"])
    available = {u["semantic_unit_id"] for u in ir["source_input"]["units"]}
    adjacency = {uid: set() for uid in selected}
    footprints = {uid: set() for uid in selected}
    gaps = [{"kind": "unresolved_requirement", "unit_ids": [r["unit_id"]], "details": r["unresolved"]}
            for r in ir["source_check"]["requirements"] if r["status"] == "unresolved"]
    for relation in ir["relations"]:
        for a, b in combinations({s["unit_id"] for s in relation["sources"]}, 2):
            adjacency[a].add(b)
            adjacency[b].add(a)
    ops = {o["id"]: o for o in ir["operations"]}
    for occurrence in ir["operation_occurrences"]:
        if not occurrence["scope_possible"]:
            continue
        op = ops[occurrence["operation"]]
        footprint = footprints[occurrence["source"]["unit_id"]]
        footprint.update(map(tuple, op["add"] + op["delete"]))
        for condition in [occurrence["activation"], op["guard"]] + [
                g["condition"] for g in op["temporal_guards"]]:
            footprint.update(tuple(r["fact"]) for r in reads(condition))
    for constraint in ir["semantic_constraints"]:
        if constraint["kind"] == "trace":
            continue
        if possible(constraint["scope"]) is False:
            continue
        if "context" in constraint and possible(next(d["activation"] for d in ir["obligations"]
                if d["id"] == constraint["context"])) is False:
            continue
        footprint = footprints[constraint["source"]["unit_id"]]
        for condition in (constraint["scope"], constraint["predicate"]):
            footprint.update(tuple(r["fact"]) for r in reads(condition))
        for event in ir["environment"]:
            if "event" in constraint and event.get("semantic_event") == constraint["event"]:
                footprint.update(map(tuple, event["add"] + event["delete"]))
                footprint.update(tuple(r["fact"]) for r in reads(event["guard"]))
    # Shared observations/guards also prevent a claim of independence. Neither
    # this adjacency nor environment coupling introduces a configuration edge.
    for a, b in combinations(sorted(selected), 2):
        coupled = bool(footprints[a] & footprints[b])
        for event in ir["environment"]:
            touched = set(map(tuple, event["add"] + event["delete"]))
            touched.update(tuple(r["fact"]) for r in reads(event["guard"]))
            coupled |= bool(touched & footprints[a] and touched & footprints[b])
        if coupled:
            adjacency[a].add(b)
            adjacency[b].add(a)
    remaining, components = set(selected), []
    while remaining:
        todo, component = [min(remaining)], set()
        while todo:
            uid = todo.pop()
            if uid not in component:
                component.add(uid)
                todo.extend(adjacency[uid] - component)
        remaining -= component
        components.append({"unit_ids": sorted(component)})
    component_of = {uid: i for i, c in enumerate(components) for uid in c["unit_ids"]}
    for link in ir["profile"].get("required_connections", []):
        left, right = link["left"], link["right"]
        if left not in selected or left == right or not link.get("reason"):
            raise ValueError("required connection needs a selected left unit, distinct right unit and reason")
        if right not in selected or component_of[left] != component_of[right]:
            gaps.append({"kind": "outside_selected_scope" if right in available - selected else
                         "missing_requirement" if right not in available else "unresolved_connection",
                         "unit_ids": [left, right], "reason": link["reason"], "required": True})
    handles = {r["id"]: r["unit_id"] for key in ("nodes", "bindings") for r in ir["source_input"][key]}
    for link in (proposal or {}).get("links", []):
        participants = sorted({handles[p] for p in link["participants"] if p in handles} & selected)
        if len(participants) > 1:
            gaps.append({"kind": "unverified_relation_proposal", "unit_ids": participants,
                         "proposal_id": link["id"], "relation_kind": link["kind"],
                         "candidate": link,
                         "reason": "Textual relation claims require a checked instance-level interpretation."})
    for component in components:
        local = [g for g in gaps if set(g["unit_ids"]) & set(component["unit_ids"])]
        component.update(status="unresolved" if local else "independence_unproven" if gaps else "independent_under_profile"
                         if len(components) > 1 else "connected_under_profile", gaps=local)
    return {"components": components, "gaps": gaps,
            "boundary": "Independence only within selected finite contracts. Unmentioned missing RFC "
                        "requirements cannot be inferred from disconnectedness alone."}
