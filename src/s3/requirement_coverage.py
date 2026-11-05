"""Account for every supplied S2 unit, including deliberate scope exclusions.

Scope reasons are authored profile input. Unselected runtime units are probed
with the existing lowerer; a probe reports encountered blockers, not all gaps.
"""
from collections import Counter
from copy import deepcopy

from executable_composition import lower


def inventory(packet, profile, graph, ir):
    selected = set(profile["unit_ids"])
    rows = []
    for unit in packet["units"]:
        uid = unit["semantic_unit_id"]
        note = profile.get("scope_notes", {}).get(uid, {})
        row = {"unit_id": uid, "selected": uid in selected,
               "scope_decision": "selected" if uid in selected else note.get("disposition", "unspecified"),
               "reason": note.get("reason", "Selected by the profile." if uid in selected
                                  else "No scope rationale supplied."),
               "needed": note.get("needed", []), "evidence": unit["evidence"]}
        if uid not in selected and note.get("disposition") == "excluded":
            row.update(status="excluded_from_runtime_scope", probe="not_requested", blockers=[])
        else:
            candidate = ir
            if uid not in selected:
                isolated = deepcopy(profile)
                isolated["unit_ids"] = [uid]
                isolated.pop("required_connections", None)
                candidate = lower(packet, isolated, graph)
            row["probe"] = "selected_composition" if uid in selected else "isolated_lowering_only"
            row["blockers"] = candidate["blockers"] if uid not in selected else [
                b for b in candidate["blockers"] if b.get("unit_id") == uid or
                any(s.get("unit_id") == uid for s in b.get("sources", [])) or
                (not b.get("unit_id") and not b.get("sources"))]
            row["source_check"] = candidate["source_check"]["status"]
            row["status"] = ("blocked" if row["blockers"] else
                             "selected_and_lowered" if uid in selected else "not_selected_but_lowerable")
        rows.append(row)
    return {"source_s2_sha256": packet["source_s2_sha256"],
            "profile_sha256": ir["profile_sha256"],
            "scope": "All units in the validated input packet, not the complete RFC.",
            "boundary": "Lowering is not execution or semantic proof. Unselected probes stop at encountered "
                        "blockers; scope reasons and needed items are authored, not automatically inferred.",
            "summary": {"total": len(rows), "selected": len(selected),
                        "by_status": dict(Counter(r["status"] for r in rows)),
                        "by_scope_decision": dict(Counter(r["scope_decision"] for r in rows))},
            "requirements": rows}
