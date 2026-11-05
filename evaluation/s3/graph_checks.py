"""Replay checks for instantiated finite configuration graphs."""

from executable_contracts import canonical, sha


def check_graph(ir, graph):
    """Replay each state, detecting extra/missing edges, effects and duty changes."""
    from finite_execution import Configuration, initial, serialize_state, successors

    errors, checked = [], 0
    if graph["executable_ir_sha256"] != sha(ir):
        errors.append({"kind": "different_interpretation"})
    states = graph["states"]
    if len(set(map(canonical, graph["edges"]))) != len(graph["edges"]):
        errors.append({"kind": "duplicate_edge"})
    for edge in graph["edges"]:
        if any(type(edge[k]) is not int or not 0 <= edge[k] < len(states) for k in ("from", "to")):
            errors.append({"kind": "invalid_edge_endpoint", "edge": edge})
    if states[graph["initial"]] != serialize_state(ir, initial(ir)):
        errors.append({"kind": "initial_configuration_changed"})
    by_state = {canonical(s): i for i, s in enumerate(states)}
    if len(by_state) != len(states):
        errors.append({"kind": "duplicate_configuration"})
    reachable = {graph["initial"]}
    for i, serialized in enumerate(states):
        try:
            activations = {a["obligation"]: a for a in serialized["activations"]}
            obligations = {d["id"]: d for d in serialized["obligations"]}
            state = Configuration(frozenset(map(tuple, serialized["facts"])),
                                  frozenset(serialized["used_events"]),
                                  frozenset(j for j, d in enumerate(ir["obligations"]) if d["id"] in activations),
                                  tuple(activations.get(d["id"], {}).get("occurrence") for d in ir["obligations"]),
                                  tuple(frozenset(obligations[d["id"]]["completed_operations"]) for d in ir["obligations"]),
                                  frozenset(serialized["violations"]))
            if serialize_state(ir, state) != serialized:
                errors.append({"kind": "configuration_metadata_changed", "state": i})
            expected = set()
            for label, target in successors(ir, state):
                target_id = by_state.get(canonical(serialize_state(ir, target)))
                if target_id is None:
                    if graph["complete"]:
                        errors.append({"kind": "missing_configuration", "from": i, "operation": label["id"]})
                    continue
                expected.add(canonical({"from": i, "to": target_id, **label}))
            actual = {canonical(e) for e in graph["edges"] if e["from"] == i}
            for edge in actual - expected:
                errors.append({"kind": "unsupported_edge", "edge": edge})
            if graph["complete"] and expected - actual:
                errors.append({"kind": "missing_edges", "from": i, "count": len(expected - actual)})
            checked += len(actual)
        except (KeyError, TypeError, ValueError) as exc:
            errors.append({"kind": "invalid_configuration", "state": i, "reason": str(exc)})
    while True:
        extended = reachable | {e["to"] for e in graph["edges"] if e["from"] in reachable}
        if extended == reachable:
            break
        reachable = extended
    if reachable != set(range(len(states))):
        errors.append({"kind": "unreachable_or_invalid_configurations"})
    exercised = []
    for uid in ir["profile"]["unit_ids"]:
        ids = {d["id"] for d in ir["obligations"] if d["source"]["unit_id"] == uid}
        active = {a["obligation"] for s in states for a in s["activations"]} & ids
        exercised.append({"unit_id": uid, "instances": len(ids), "activated_instances": len(active),
                          "status": "exercised" if active else "not_exercised_in_scenario"})
    return {"status": "failed" if errors else "pass" if graph["complete"] else "incomplete",
            "checked_edges": checked, "errors": errors,
            "requirement_exercise": exercised,
            "boundary": "Replay consistency with the checked IR; not an independent proof of the interpreter."}

