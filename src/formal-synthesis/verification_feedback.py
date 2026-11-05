"""Turn S4 counterexamples into source-correlated S3 dependency work items."""
from executable_contracts import Contracts, sha


def feedback(ir, verification, graph):
    contracts = Contracts(ir["profile"], ir["source_input"], graph)
    duties = {d["id"]: d for d in ir["obligations"]}
    properties = {p["id"]: p for p in ir["semantic_constraints"]}
    tasks = []
    for check in verification["checks"]:
        if check["status"] != "counterexample":
            continue
        duty = duties.get(check["id"])
        prop = properties.get(check["id"])
        if duty and duty["kind"] != "duty":
            duty = None
        sources = check["sources"]
        has_idle = any(e["kind"] == "environment_idle" for e in check["trace"])
        kind = ("scheduling_or_progress" if has_idle else
                "obligation_lifecycle_or_operation_contract" if duty else "satisfaction_constraint")
        query = " ".join(ref["unit_id"] for ref in sources)
        source_ids = {sid for ref in sources for sid in ref["evidence_ids"]}
        tasks.append({
            "id": "feedback-" + sha([check["id"], check["raw_result"]])[:20],
            "kind": kind, "status": "unresolved", "property": check["id"],
            "sources": sources, "substitution": (duty or prop or {}).get("substitution", {}),
            "trigger": duty["activation"] if duty else None,
            "required_task": duty["task"] if duty else None,
            "counterexample": check["raw_result"], "trace": check["trace"],
            "retrieval": contracts.retrieve(query, source_ids),
            "next_action": "Review source applicability, interface effects and scenario assumptions; "
                           "do not waive, fulfill or retire a duty merely to eliminate this counterexample.",
            "boundary": "Candidate diagnosis for this model, not a claim that the RFC is inconsistent.",
        })
    return {"representation": "s4_semantic_feedback", "tasks": tasks,
            "verification_status": verification["status"],
            "automatic_semantic_changes": False}
