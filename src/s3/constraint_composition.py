"""Compose scoped requirement instances, not an independently authored machine.

Checks are relative to explicit finite contracts. Exact ground atoms establish
shared state; neither matching words nor matching nominal types prove identity.
Interference is a candidate interaction, not proof that the RFC contradicts itself.
"""
from __future__ import annotations

from itertools import combinations

from executable_contracts import sha


RELATION_RULES = {
    "same_operation": "Same contract and role arguments: share one step; keep each activation separate.",
    "scoped_precondition": "Conjoin (active source branch implies condition); creates no action or duty.",
    "state_handoff": "Write the exact ground location, then re-evaluate the consumer guard; no forced step.",
    "changes_applicability": "Re-evaluate the whole activation after the write; retain existing duties.",
    "choice": "Preserve any branches; a satisfied choice stops authorizing its unchosen alternatives.",
    "all_tasks": "Preserve all tasks; do not merge their operations into one atomic step.",
    "effect_interference": "Keep opposite writes as separate steps; report incompatibility when witnessed.",
}


def possible(expr):
    """Reject statically false scopes, retaining unknown dynamic observations."""
    if type(expr) is bool:
        return expr
    op, value = next(iter(expr.items()))
    if op == "fact":
        return None
    if op == "eq":
        # Ground contracts may compare Boolean fact expressions as well as scalars.
        if any(isinstance(x, dict) for x in value):
            return None
        return type(value[0]) is type(value[1]) and value[0] == value[1]
    if op == "not":
        item = possible(value)
        return None if item is None else not item
    items = [possible(x) for x in value]
    if op == "all":
        return False if False in items else None if None in items else True
    if op == "any":
        return True if True in items else None if None in items else False
    raise ValueError("unknown scoped condition")


def reads(expr, path=""):
    """Return exact atom occurrences; polarity alone is not a causal proof."""
    if not isinstance(expr, dict):
        return []
    op, value = next(iter(expr.items()))
    if op == "fact":
        return [{"fact": value, "expression_path": path}]
    if op == "not":
        return reads(value, path + "/not")
    return [r for i, part in enumerate(value)
            for r in reads(part, f"{path}/{op}/{i}")]


def compose(packet, contracts, compiler):
    contexts = {d["id"]: d for d in compiler.duties}
    bindings = {b["id"]: b for b in packet["bindings"]}
    nodes = {(n["unit_id"], n["path"]): n for n in packet["nodes"]}
    occurrences = []
    for original in compiler.occurrences:
        context = contexts[original["context"]]
        node = nodes[original["source"]["unit_id"], original["source"]["path"]]
        occurrences.append({
            **original, "substitution": context["substitution"],
            "activation": context["activation"],
            "activation_sources": context["activation_sources"],
            "ancestors": node["ancestors"],
            "scope_possible": possible(context["activation"]) is not False,
        })
    relations, blockers = [], []

    def add(kind, left, right, **details):
        record = {"kind": kind, "left": left["id"], "right": right["id"],
                  "sources": [left["source"], right["source"]], "rule": kind, **details}
        record["id"] = "relation-" + sha(record)[:20]
        record["status"] = "checked_under_contracts"
        relations.append(record)
        return record["id"]

    def substitution_pair(left, right):
        a, b = left["substitution"], right["substitution"]
        return {
            "left": a, "right": b,
            "equal_objects": [
                {"left_binding": x, "right_binding": y, "object": a[x],
                 "type": contracts.concepts[bindings[x]["concept"]]}
                for x in a for y in b if a[x] == b[y]
                and contracts.concepts[bindings[x]["concept"]] ==
                contracts.concepts[bindings[y]["concept"]]
            ],
        }

    # Occurrence identity requires the same interpreted operation AND all roles.
    live = [o for o in occurrences if o["scope_possible"]]
    def groups(context, task, path):
        for operator in ("all", "any"):
            if operator in task:
                add("choice" if operator == "any" else "all_tasks", context, context,
                    source_path=path, task=task, substitution=context["substitution"],
                    applicability=context["activation"])
                for i, child in enumerate(task[operator]):
                    groups(context, child, f"{path}/args/items/{i}")
    for context in contexts.values():
        groups(context, context["task"], context["source"]["path"] + "/args/body")

    for left, right in combinations(live, 2):
        if left["context"] == right["context"]:
            continue
        if left["operation"] == right["operation"]:
            add("same_operation", left, right,
                substitution=substitution_pair(left, right),
                applicability={"left": left["activation"], "right": right["activation"]},
                meaning="One step may meet multiple active requirements; activation remains separate.")

    # Relate concrete effect locations to another requirement's condition reads.
    # This keeps changes to applicability separate from co-enablement/atomicity.
    for left in live:
        operation = compiler.rules[left["operation"]]
        for context in compiler.duties:
            if context["id"] == left["context"] or possible(context["activation"]) is False:
                continue
            for read in reads(context["activation"]):
                for change in ("add", "delete"):
                    if read["fact"] in operation[change]:
                        add("changes_applicability", left, context,
                            substitution=substitution_pair(left, context),
                            location=read, change=change,
                            consumer_condition=context["activation"],
                            consumer_condition_sources=context["activation_sources"],
                            effect_basis=operation["effect_basis"],
                            meaning="Exact shared state location; does not cancel an activated duty.")

        for right in live:
            if left["operation"] == right["operation"]:
                continue
            consumer = compiler.rules[right["operation"]]
            conditions = [("operation_guard", consumer["guard"])] + [
                ("temporal_guard", g["condition"]) for g in compiler.gates
                if g["operation"] == right["operation"] and g["duty"] == right["context"]]
            for role, condition in conditions:
                for read in reads(condition):
                    for change in ("add", "delete"):
                        if read["fact"] in operation[change]:
                            add("state_handoff", left, right,
                                substitution=substitution_pair(left, right), location=read,
                                change=change, consumer_role=role, consumer_condition=condition,
                                applicability={"left": left["activation"], "right": right["activation"]},
                                effect_basis=operation["effect_basis"],
                                history=read["fact"][0] in contracts.profile.get("history_facts", []))

    # Opposite writes are potential interference between steps, not an automatic
    # conflict: source branches, schedules and reachability still matter.
    for left, right in combinations(live, 2):
        if left["operation"] == right["operation"]:
            continue
        a, b = compiler.rules[left["operation"]], compiler.rules[right["operation"]]
        opposite = ({tuple(f) for f in a["add"]} & {tuple(f) for f in b["delete"]}) | (
            {tuple(f) for f in b["add"]} & {tuple(f) for f in a["delete"]})
        if opposite:
            add("effect_interference", left, right,
                substitution=substitution_pair(left, right),
                locations=sorted(map(list, opposite)),
                applicability={"left": left["activation"], "right": right["activation"]},
                meaning="Potential sequential interference; no forced atomic merge or priority.")

    for gate in compiler.gates:
        related = [o for o in live if o["operation"] == gate["operation"]]
        for occurrence in related:
            context = contexts[gate["duty"]]
            if possible(context["activation"]) is False:
                continue
            add("scoped_precondition", occurrence, context,
                condition=gate["condition"], condition_source=gate["condition_source"],
                branch_witnesses=gate["branch_witnesses"],
                applicability=context["activation"],
                meaning="Apply as an implication under the source activation and branch witnesses.")

    for operation in compiler.rules.values():
        own = [o for o in occurrences if o["operation"] == operation["id"]]
        enabled_by = sorted({o["context"] for o in own if o["mode"] == "duty"})
        capabilities = sorted({o["context"] for o in own if o["mode"] == "permitted"})
        realizations = sorted({o["context"] for o in own if o["mode"] == "realization"})
        operation["enablement"] = {
            "pending_requirements": enabled_by,
            "contract_capabilities": capabilities if operation["capability"] else [],
            "realization_contexts": realizations if operation["realization_capability"] else [],
        }
        if realizations and not operation["realization_capability"]:
            blockers.append({"kind": "behavior_basis", "symbol": operation["contract"],
                             "reason": "boundary satisfaction does not itself authorize a preparation operation",
                             "sources": operation["sources"]})
        # An only_after constraint is not a positive source of behavior.
        if not enabled_by and capabilities and not operation["capability"]:
            blockers.append({
                "kind": "behavior_basis", "symbol": operation["contract"],
                "reason": "only_after supplies a constraint but no positive behavior basis",
                "sources": operation["sources"],
                "retrieval": contracts.retrieve(operation["contract"], [
                    e for source in operation["sources"] for e in source["evidence_ids"]]),
            })
        operation["match"] = {"arguments": operation["arguments"],
                              "occurrences": [o["id"] for o in own]}
        operation["constraint_composition"] = {
            "enablement": "disjunction_of_pending_requirements_or_explicit_capabilities",
            "precondition": "contract_guard_then_state_and_step_constraints_in_normative_mode",
            "branching": "preserve_source_task_tree",
            "duty_lifetime": "retain_until_matching_completion",
        }
        operation["frame"] = "All facts outside add/delete and unrelated obligations are unchanged."
        own_ids = {o["id"] for o in own}
        operation["relation_ids"] = [r["id"] for r in relations
                                    if r["left"] in own_ids or r["right"] in own_ids]
    return {
        "relation_rules": RELATION_RULES,
        "requirement_instances": list(contexts.values()),
        "operation_occurrences": occurrences, "relations": relations, "blockers": blockers,
        "composition_boundary": (
            "Scoped identity, exact shared state, source choices and conditional guards checked "
            "under authored contracts. No automatic evidence entailment or arbitrary relation proof."),
    }
