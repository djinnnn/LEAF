"""Source-linked satisfaction semantics, separate from behavior/effect contracts.

Interpretations are authored decisions. Unknown or competing meanings remain
dependencies; no default interprets every `when` as an eventual response.
"""
from copy import deepcopy

from executable_contracts import DependencyError, evaluate, sha
from structured_input import expression


def interpretation(profile, uid, path):
    matches = [r for r in profile.get("requirement_semantics", [])
               if r["unit_id"] == uid and r["path"] == path]
    if len(matches) != 1 or matches[0].get("status") != "resolved":
        status = ("ambiguous" if len(matches) > 1 else
                  matches[0].get("status", "unresolved") if matches else "unresolved")
        raise DependencyError("requirement_semantics", uid, status,
                              {"path": path, "status": status, "interpretations": deepcopy(matches)})
    decision = matches[0]
    if decision["kind"] not in {"configuration", "step", "trace"}:
        raise DependencyError("requirement_semantics", uid, "unsupported satisfaction kind", decision)
    if not decision.get("assumption_ids") or not set(decision["assumption_ids"]) <= profile["assumptions"].keys():
        raise ValueError("satisfaction interpretation needs explicit assumptions")
    if decision["kind"] == "trace" and decision.get("window") != "eventually_after_activation":
        raise DependencyError("requirement_semantics", uid, "unsupported trace window", decision)
    return deepcopy(decision)


def boundary_constraint(interpreter, unit, node, path, env, guards, guard_sources, decision):
    """Ground a state/step property using source arguments, not operation effects."""
    if decision["kind"] == "trace":
        return None
    body = node["args"]["body"]
    if body["kind"] != "call":
        raise DependencyError("requirement_semantics", unit["semantic_unit_id"],
                              "non-trace task combinations need an explicit interpretation", decision)
    definition, arguments = interpreter.call(body, env, unit, path + "/args/body")
    if "satisfaction" not in definition:
        raise DependencyError("satisfaction_predicate", body["name"], "missing satisfaction predicate")
    result = {"kind": decision["kind"], "scope": {"all": guards},
              "predicate": interpreter.contracts.boolean(definition["satisfaction"], arguments),
              "basis": {"contract": definition["id"], "assumption_ids": decision["assumption_ids"],
                        "arguments": arguments}}
    if decision["kind"] == "step":
        anchor = decision["anchor"]
        positions = [i for i, ref in enumerate(guard_sources) if ref["path"] == anchor]
        if len(positions) != 1 or decision.get("phase") not in {"before", "after"}:
            raise DependencyError("boundary_anchor", anchor, "boundary must identify one source condition and phase")
        row = interpreter.rows[unit["semantic_unit_id"], anchor]
        ast = expression(interpreter.packet, row["id"])
        if ast["kind"] != "call":
            raise DependencyError("boundary_anchor", anchor, "compound boundary needs explicit interpretation")
        anchor_definition, bindings = interpreter.call(ast, env, unit, anchor)
        events = [e for e in interpreter.contracts.profile["events"]
                  if e.get("semantic_event", {}).get("name") == decision["event"]]
        if not events:
            raise DependencyError("boundary_event", decision["event"], "no declared event family")
        for event in events:
            args = event["semantic_event"]["arguments"]
            signature = anchor_definition["signature"]
            if set(args) != set(signature) or not all(
                    interpreter.contracts.compatible(args[k], typ) for k, typ in signature.items()):
                raise DependencyError("boundary_event", decision["event"], "event arguments violate anchor types")
        result.update(scope={"all": [g for i, g in enumerate(guards) if i != positions[0]]},
                      phase=decision["phase"], event={"name": decision["event"], "arguments": bindings},
                      anchor=guard_sources[positions[0]])
    return result


def constraints(ir):
    """One vocabulary for state, step and persistent response constraints."""
    rows = []
    contexts = {d["id"]: d for d in ir["obligations"]}
    for d in contexts.values():
        base = {"id": d["id"], "source": d["source"], "substitution": d["substitution"],
                "interpretation": d["satisfaction"]}
        if d["constraint"] is not None:
            rows.append({**base, **d["constraint"]})
        elif d["kind"] == "duty":
            rows.append({**base, "kind": "trace", "activation": d["activation"],
                         "task": d["task"], "window": "eventually_after_activation",
                         "interruption": d["interruption"]})
    for gate in ir["temporal_constraints"]:
        d = contexts[gate["duty"]]
        rows.append({"id": "constraint-" + sha(gate)[:20], "kind": "step", "phase": "before",
                     "source": gate["source"], "substitution": d["substitution"],
                     "scope": True, "operation": gate["operation"], "context": gate["duty"],
                     "branch_witnesses": gate["branch_witnesses"], "predicate": gate["condition"],
                     "interpretation": {"rule": "only_after_is_necessary_not_eventual"}})
    return rows


def applies(row, state, edge=None):
    facts = frozenset(map(tuple, state["facts"]))
    if row["kind"] == "trace" or not evaluate(row["scope"], facts):
        return False
    if row["kind"] == "configuration":
        return True
    if edge is None:
        return False
    if "event" in row and edge.get("semantic_event") != row["event"]:
        return False
    if "operation" in row and (edge["kind"] != "operation" or edge["id"] != row["operation"]):
        return False
    if "context" in row:
        if row["context"] not in {a["obligation"] for a in state["activations"]}:
            return False
        done = next(d["completed_operations"] for d in state["obligations"] if d["id"] == row["context"])
        if not all(set(w) & set(done) for w in row["branch_witnesses"]):
            return False
    return True


def evaluate_step(ir, before, edge, after):
    checked, violated = [], []
    for row in ir["semantic_constraints"]:
        scope_state = after if row["kind"] == "configuration" else before
        if not applies(row, scope_state, edge):
            continue
        checked.append(row["id"])
        target = before if row.get("phase") == "before" else after
        if not evaluate(row["predicate"], frozenset(map(tuple, target["facts"]))):
            violated.append(row["id"])
    return checked, violated


def check_semantics(ir, graph):
    """Check predicates against actual states/edges, without trusting guard flags.

    This does not independently establish the natural-language interpretation.
    Trace liveness belongs to S4; S3's stranded-duty search is weaker.
    """
    by_id = {r["id"]: r for r in ir["semantic_constraints"]}
    exercised, findings = set(), []
    incoming = {}
    for e in graph["edges"]:
        if e["to"] != graph["initial"]:
            incoming.setdefault(e["to"], e)

    def trace(state):
        result, seen = [], set()
        while state != graph["initial"] and state not in seen and state in incoming:
            seen.add(state)
            e = incoming[state]
            result.append(e)
            state = e["from"]
        return list(reversed(result))

    def record(violated, state, edge=None):
        for identifier in violated:
            if any(f["constraint"] == identifier for f in findings):
                continue
            row = by_id[identifier]
            findings.append({"constraint": identifier, "kind": row["kind"], "source": row["source"],
                             "substitution": row["substitution"], "state": state,
                             "trace": trace(state) + ([edge] if edge else [])})
    for i, state in enumerate(graph["states"]):
        exercised.update(a["obligation"] for a in state["activations"] if a["obligation"] in by_id
                         and by_id[a["obligation"]]["kind"] == "trace")
        checked, violated = evaluate_step(ir, state, None, state)
        exercised.update(checked)
        record(violated, i)
    for edge in graph["edges"]:
        checked, violated = evaluate_step(ir, graph["states"][edge["from"]], edge,
                                          graph["states"][edge["to"]])
        exercised.update(checked)
        record(violated, edge["from"], edge)
    rows = []
    for row in by_id.values():
        if row["kind"] == "trace":
            status = "requires_liveness_check" if row["id"] in exercised else "not_exercised"
        else:
            status = ("counterexample" if any(f["constraint"] == row["id"] for f in findings) else
                      "incomplete" if not graph["complete"] else
                      "pass" if row["id"] in exercised else "not_exercised")
        rows.append({"id": row["id"], "kind": row["kind"], "source": row["source"], "status": status})
    unexercised_units = sorted({r["source"]["unit_id"] for r in by_id.values()} -
                              {by_id[k]["source"]["unit_id"] for k in exercised})
    return {"status": "counterexample" if findings else "incomplete" if not graph["complete"] else
                      "checked_with_unexercised_requirements" if unexercised_units else "checked",
            "model_role": ir["profile"].get("model_role", "normative"), "constraints": rows,
            "unexercised_units": unexercised_units,
            "findings": findings, "unexercised": [r["id"] for r in rows if r["status"] == "not_exercised"],
            "boundary": "State/step predicates under explicit interpretations; trace liveness is not proved here."}
