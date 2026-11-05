"""Finite executable configurations with persistent, instance-correlated duties."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, replace

from executable_contracts import evaluate, sha
from executable_composition import actions, enabled_actions, satisfied
from satisfaction_semantics import evaluate_step


@dataclass(frozen=True)
class Configuration:
    facts: frozenset
    used_events: frozenset
    activated: frozenset
    activated_by: tuple
    done: tuple
    violations: frozenset


def activate(ir, state, occurrence):
    active = set(state.activated)
    triggers = list(state.activated_by)
    for i, obligation in enumerate(ir["obligations"]):
        if i not in active and evaluate(obligation["activation"], state.facts):
            active.add(i)
            triggers[i] = occurrence
    # A false current applicability condition does not delete a prior duty.
    return Configuration(state.facts, state.used_events, frozenset(active),
                         tuple(triggers), state.done, state.violations)


def initial(ir):
    state = activate(ir, Configuration(
        frozenset(tuple(f) for f in ir["profile"]["initial_facts"]),
        frozenset(), frozenset(),
        tuple(None for _ in ir["obligations"]),
        tuple(frozenset() for _ in ir["obligations"]), frozenset()), "initial")
    serialized = serialize_state(ir, state)
    _, violated = evaluate_step(ir, serialized, None, serialized)
    return replace(state, violations=frozenset(violated))


def pending(ir, state, i):
    return (ir["obligations"][i]["kind"] == "duty" and i in state.activated
            and not satisfied(ir["obligations"][i]["task"], state.done[i]))


def gate_applies(gate, state, index):
    i = index[gate["duty"]]
    return (i in state.activated and all(
        set(witnesses) & state.done[i] for witnesses in gate["branch_witnesses"]))


def activation_records(ir, before, after):
    return [{"requirement": ir["obligations"][i]["id"],
             "source": ir["obligations"][i]["source"],
             "substitution": ir["obligations"][i]["substitution"],
             "occurrence": after.activated_by[i]}
            for i in sorted(after.activated - before.activated)]


def candidates(ir, state):
    index = {d["id"]: i for i, d in enumerate(ir["obligations"])}
    for event_index, event in enumerate(ir["environment"]):
        if event["id"] in state.used_events or not evaluate(event["guard"], state.facts):
            continue
        facts = (state.facts - frozenset(map(tuple, event["delete"]))) | frozenset(map(tuple, event["add"]))
        target = activate(ir, Configuration(facts, state.used_events | {event["id"]},
                                           state.activated, state.activated_by, state.done,
                                           state.violations), "observation:" + event["id"])
        yield {"kind": "observation", "id": event["id"], "sources": [],
               **({"semantic_event": event["semantic_event"]} if "semantic_event" in event else {}),
               "effect_basis": {"kind": "environment_contract", "profile_sha256": ir["profile_sha256"],
                                "path": f"/events/{event_index}"},
               "activated_requirements": activation_records(ir, state, target),
               "delta": {"add": sorted(map(list, facts - state.facts)),
                         "delete": sorted(map(list, state.facts - facts))}}, target
    for operation in ir["operations"]:
        key = operation["id"]
        enablement = operation["enablement"]
        demanded_by = [d for d in enablement["pending_requirements"]
                       if pending(ir, state, index[d]) and key in enabled_actions(
                           ir["obligations"][index[d]]["task"], state.done[index[d]])]
        permitted_by = [d for d in enablement["contract_capabilities"]
                        if any(g["duty"] == d and gate_applies(g, state, index)
                               for g in ir["temporal_constraints"] if g["operation"] == key)]
        demanded, permitted = bool(demanded_by), bool(permitted_by)
        realizations = [d for d in enablement["realization_contexts"]
                        if index[d] in state.activated and key not in state.done[index[d]]
                        and evaluate(ir["obligations"][index[d]]["activation"], state.facts)]
        if not (demanded or permitted or realizations) or not evaluate(operation["guard"], state.facts):
            continue
        enforced = [g for g in ir["temporal_constraints"] if g["operation"] == key
                    and gate_applies(g, state, index)] if ir["profile"].get("model_role", "normative") == "normative" else []
        facts = (state.facts - frozenset(map(tuple, operation["delete"]))) | frozenset(map(tuple, operation["add"]))
        done = list(state.done)
        for i in state.activated:
            if pending(ir, state, i) and key in enabled_actions(
                    ir["obligations"][i]["task"], state.done[i]):
                done[i] = done[i] | {key}
        for identifier in realizations:
            done[index[identifier]] = done[index[identifier]] | {key}
        target = activate(ir, Configuration(facts, state.used_events, state.activated,
                                           state.activated_by, tuple(done), state.violations), "operation:" + key)
        yield {"kind": "operation", "id": key, "contract": operation["contract"],
               "sources": operation["sources"], "match": operation["match"],
               "enabled_by": demanded_by, "capability_contexts": permitted_by,
               "realization_contexts": realizations,
               "applied_constraints": [g["source"] for g in enforced],
               "relation_ids": operation["relation_ids"],
               "effect_basis": operation["effect_basis"],
               "activated_requirements": activation_records(ir, state, target),
               "delta": {"add": sorted(map(list, facts - state.facts)),
                         "delete": sorted(map(list, state.facts - facts))}}, target
    if ir["profile"].get("allow_idle", False):
        yield {"kind": "environment_idle", "id": "idle", "sources": [],
               "effect_basis": {"kind": "environment_contract", "profile_sha256": ir["profile_sha256"],
                                "path": "/allow_idle"},
               "activated_requirements": [], "delta": {"add": [], "delete": []}}, state


def successors(ir, state):
    before = serialize_state(ir, state)
    for label, target in candidates(ir, state):
        checked, violated = evaluate_step(ir, before, label, serialize_state(ir, target))
        if violated and ir["profile"].get("model_role", "normative") == "normative":
            continue
        target = replace(target, violations=target.violations | frozenset(violated))
        yield {**label, "semantic_constraints": checked, "semantic_violations": violated}, target


def serialize_state(ir, state):
    return {
        "facts": sorted(map(list, state.facts)), "used_events": sorted(state.used_events),
        "violations": sorted(state.violations),
        "obligations": [
            {"id": d["id"], "kind": d.get("kind", "duty"), "status": (
                "inactive" if i not in state.activated else
                "active_constraint" if d.get("kind") != "duty" else
                "pending" if pending(ir, state, i) else "fulfilled"),
             "completed_operations": sorted(state.done[i])}
            for i, d in enumerate(ir["obligations"])],
        "activations": [
            {"obligation": ir["obligations"][i]["id"], "occurrence": state.activated_by[i],
             "substitution": ir["obligations"][i]["substitution"]}
            for i in sorted(state.activated)],
    }


def explore(ir, max_states=10000):
    if not ir["transition_ready"]:
        raise ValueError("unresolved dependencies block transition generation")
    if type(max_states) is not int or max_states < 1:
        raise ValueError("max_states must be positive")
    first = initial(ir)
    states, identifiers, edges = [first], {first: 0}, []
    queue = deque([first])
    complete = True
    while queue:
        state = queue.popleft()
        for label, target in successors(ir, state):
            if target not in identifiers:
                if len(states) >= max_states:
                    complete = False
                    continue
                identifiers[target] = len(states)
                states.append(target)
                queue.append(target)
            edges.append({"from": identifiers[state], "to": identifiers[target], **label})
    activated = [d["id"] for i, d in enumerate(ir["obligations"])
                 if d.get("kind") == "duty"
                 if any(i in s.activated for s in states)]
    exercised = sorted({e["id"] for e in edges if e["kind"] == "operation"})
    result = {
        "executable_ir_sha256": sha(ir),
        "initial": 0, "complete": complete, "max_states": max_states,
        "states": [serialize_state(ir, s) for s in states], "edges": edges,
        "activated_obligations": activated, "exercised_operations": exercised,
        "boundary": "Exhaustive only for this finite object domain and single-activation scenario.",
    }
    result["composition_findings"] = diagnose_obligations(ir, result)
    return result


def diagnose_obligations(ir, graph):
    """Find reachable pending duties with no possible future fulfillment.

    Existence of a fulfilling path is not a liveness proof (no fairness assumed).
    Absence is meaningful only when exploration is complete.
    """
    if not graph["complete"]:
        return {"status": "incomplete", "findings": []}
    predecessors = {i: [] for i in range(len(graph["states"]))}
    incoming = {}
    for edge in graph["edges"]:
        predecessors[edge["to"]].append(edge["from"])
        if edge["to"] != graph["initial"]:
            incoming.setdefault(edge["to"], edge)
    findings = []
    for duty in ir["obligations"]:
        if duty.get("kind") != "duty":
            continue
        statuses = {
            i: next(d["status"] for d in state["obligations"] if d["id"] == duty["id"])
            for i, state in enumerate(graph["states"])
        }
        reachable = {i for i, status in statuses.items() if status == "fulfilled"}
        queue = deque(reachable)
        while queue:
            for previous in predecessors[queue.popleft()]:
                if previous not in reachable:
                    reachable.add(previous)
                    queue.append(previous)
        stranded = [i for i, status in statuses.items() if status == "pending" and i not in reachable]
        if not stranded:
            continue
        target = stranded[0]
        state = graph["states"][target]
        facts = frozenset(map(tuple, state["facts"]))
        active = {a["obligation"] for a in state["activations"]}
        completed = {d["id"]: set(d["completed_operations"]) for d in state["obligations"]}
        relevant = actions(duty["task"])
        constraints = [
            {**g, "holds": evaluate(g["condition"], facts)}
            for g in ir["temporal_constraints"] if g["operation"] in relevant
            and g["duty"] in active
            and all(set(witnesses) & completed[g["duty"]] for witnesses in g["branch_witnesses"])
        ]
        trace, current = [], target
        while current != graph["initial"]:
            edge = incoming[current]
            trace.append(edge)
            current = edge["from"]
        findings.append({
            "kind": "unfulfillable_obligation", "status": "witnessed_under_finite_profile",
            "obligation": duty["id"], "source": duty["source"],
            "substitution": duty["substitution"], "state": target,
            "active_constraints": constraints,
            "operation_contracts": [
                {"operation": o["id"], "guard": o["guard"],
                 "guard_holds": evaluate(o["guard"], facts), "effect_basis": o["effect_basis"]}
                for o in ir["operations"] if o["id"] in relevant],
            "trace": list(reversed(trace)),
            "interpretation": "No fulfilling continuation exists from this reachable configuration. "
                              "Inspect requirements, operation contracts and environment assumptions; "
                              "this is not by itself a contradiction in the RFC.",
        })
    return {"status": "complete", "findings": findings}
