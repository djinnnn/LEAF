"""Source-preserving interpretation candidates and explicitly conditional compile probes.

The model chooses satisfaction meanings, never rewrites the requirement tree.
Mechanical acceptance is not evidence entailment or permission to install a profile.
"""
from copy import deepcopy

from structured_input import expression


OPERATOR_SEMANTICS = {
    "scope": "Bindings are lexical, visible in context and body. Context restricts applicability; keep it.",
    "quantify": "forall applies to each restricted object; exists asserts a restricted witness. "
                "The variable is local to restriction/body and cannot escape to a sibling or enclosing norm.",
    "norm": "The provenance keyword applies at this position; MUST alone does not determine a temporal window.",
    "all": "Every entire child must hold. Does not impose order or atomic simultaneous execution.",
    "any": "At least one entire child must hold. No mixing fragments of different children; not exclusive choice.",
    "not": "Negates the complete body in its own scope.",
    "when": "Restricts body applicability by condition; does not itself choose state, step, or eventual-response semantics.",
    "requires": "Condition is necessary for body, not sufficient permission or an eventual-body obligation.",
    "sequence": "Keeps child order; occurrence and completion semantics still require contracts.",
    "before": "Orders the indicated occurrences; does not itself supply their occurrence or identity contracts.",
    "only_after": "Body may not occur before event. Does NOT require eventual body or authorize it. "
                  "Inside a choice this gate remains in that branch, not a global condition.",
    "call": "Open vocabulary. A call can denote a predicate, behavior, or action-valued argument. "
            "Its spelling alone establishes neither effects nor permission.",
    "field": "An object's named field; reading versus writing needs a contract.",
    "ref": "Refers only to the declaration in the indexed lexical environment, not a runtime identity across units.",
    "value": "Literal value, preserved unchanged.",
    "opaque": "Uninterpreted source content; do not silently compile it.",
}


def norm_sites(packet):
    rows = {r["id"]: r for r in packet["nodes"]}
    sites = []
    for row in rows.values():
        if row["kind"] != "op" or row.get("name") != "norm":
            continue
        scopes = []
        for ancestor_id in row["ancestors"]:
            ancestor = rows[ancestor_id]
            ast = expression(packet, ancestor_id)
            path = ancestor["path"]
            if ast["kind"] == "scope":
                scopes.extend(path + f"/context/{i}" for i in range(len(ast["context"])))
            elif ast["kind"] == "quantify" and ast["restriction"] is not None:
                scopes.append(path + "/restriction")
            elif ast["kind"] == "op" and ast["name"] == "when":
                scopes.append(path + "/args/condition")
        sites.append({"unit_id": row["unit_id"], "path": row["path"],
                      "runtime_bindings": sorted(row["environment"].values()),
                      "scope_sources": scopes, "body_path": row["path"] + "/args/body"})
    return sites


def make_input(packet, arm, protocol="scoped-v3"):
    if protocol != "scoped-v3":
        raise ValueError("unknown scoped protocol")
    if arm not in {"s2_only", "with_evidence"}:
        raise ValueError("unknown experiment condition")
    supplied = {
        "condition": arm, "source_s2_sha256": packet["source_s2_sha256"],
        "units": [{"unit_id": u["semantic_unit_id"], "requirement": deepcopy(u["requirement"]),
                   "normative_keyword": u["provenance"]["normative_keyword"]} for u in packet["units"]],
        "bindings": deepcopy(packet["bindings"]),
        "sources": deepcopy(packet["sources"]) if arm == "with_evidence" else [],
        "operator_semantics": deepcopy(OPERATOR_SEMANTICS), "norm_sites": norm_sites(packet),
        "reference_uses": [{k: r[k] for k in ("unit_id", "path", "declaration")}
                           for r in packet["nodes"] if r["kind"] == "ref"],
    }
    rows = {(r["unit_id"], r["path"]): r for r in packet["nodes"]}
    for site in supplied["norm_sites"]:
        site["legal_step_anchors"] = [p for p in site["scope_sources"]
                                      if rows[site["unit_id"], p]["kind"] == "call"]
    return supplied


def decomposition(packet, site):
    """Derive the plan from S2, not from a model's prose or reconstructed tree."""
    rows = {(n["unit_id"], n["path"]): n for n in packet["nodes"]}

    def visit(path):
        node = expression(packet, rows[site["unit_id"], path]["id"])
        if node["kind"] == "op" and node["name"] in {"all", "any"}:
            return {"source": path, node["name"]: [visit(path + f"/args/items/{i}")
                    for i in range(len(node["args"]["items"]))]}
        if node["kind"] == "op" and node["name"] == "only_after":
            return {"source": path, "kind": "step_gate", "phase": "before",
                    "body": path + "/args/body", "event": path + "/args/event",
                    "implies_eventual_body": False, "provides_behavior_capability": False}
        return {"source": path, "kind": "contract_required", "source_kind": node["kind"],
                "name": node.get("name")}

    return {**deepcopy(site), "body": visit(site["body_path"])}


def audit(output, packet, supplied):
    errors = []
    sites = {(s["unit_id"], s["path"]): s for s in norm_sites(packet)}
    sources = {s["source_id"]: " ".join(s["text"].split()) for s in supplied["sources"]}
    rows = {(r["unit_id"], r["path"]): r for r in packet["nodes"]}

    def error(path, reason):
        errors.append({"path": path, "reason": reason})

    def strings(value):
        return isinstance(value, list) and all(isinstance(v, str) and v.strip() for v in value)

    def text(value):
        return isinstance(value, str) and bool(value.strip())

    def inspect():
        if not isinstance(output, dict) or set(output) != {"interpretations"} or not isinstance(output["interpretations"], list):
            error("/", "expected interpretations list")
            return
        seen = []
        for i, entry in enumerate(output["interpretations"]):
            loc = f"/interpretations/{i}"
            if not isinstance(entry, dict) or set(entry) != {"unit_id", "path", "status", "candidates", "unresolved"}:
                error(loc, "invalid interpretation entry")
                continue
            key = (entry["unit_id"], entry["path"])
            if not all(isinstance(k, str) for k in key) or key not in sites:
                error(loc, "unknown normative expression")
                continue
            seen.append(key)
            site = sites[key]
            status, candidates = entry["status"], entry["candidates"]
            if not isinstance(status, str) or status not in {"supported", "ambiguous", "unresolved"} or not isinstance(candidates, list):
                error(loc, "invalid status or candidates")
                continue
            if not strings(entry["unresolved"]) or status == "unresolved" and not entry["unresolved"]:
                error(loc, "unresolved needs an explicit reason")
            if status == "supported" and (len(candidates) != 1 or entry["unresolved"]) or status == "ambiguous" and len(candidates) < 2:
                error(loc, "status/candidate count/gaps mismatch")
            identifiers, meanings = [], []
            for j, candidate in enumerate(candidates):
                cp = loc + f"/candidates/{j}"
                if not isinstance(candidate, dict) or set(candidate) != {
                        "id", "kind", "anchor", "phase", "window", "runtime_bindings", "evidence", "rationale", "assumptions"}:
                    error(cp, "invalid candidate fields")
                    continue
                if not text(candidate["id"]) or not text(candidate["rationale"]) or not strings(candidate["assumptions"]):
                    error(cp, "missing candidate ID, rationale or assumptions")
                identifiers.append(candidate["id"])
                meanings.append([candidate[k] for k in ("kind", "anchor", "phase", "window")])
                if not strings(candidate["runtime_bindings"]) or sorted(candidate["runtime_bindings"]) != site["runtime_bindings"]:
                    error(cp, "runtime parameters must exactly match the norm lexical environment; local witnesses cannot escape")
                kind = candidate["kind"]
                if not isinstance(kind, str) or kind not in {"configuration", "step", "trace", "administrative"}:
                    error(cp, "unsupported satisfaction kind")
                    continue
                if kind == "step":
                    anchor = candidate["anchor"]
                    if not isinstance(anchor, str) or anchor not in site["scope_sources"] or rows[key[0], anchor]["kind"] != "call":
                        error(cp, "step anchor must be one source scope condition that is a call")
                    if candidate["phase"] not in ("before", "after") or candidate["window"] is not None:
                        error(cp, "step needs before/after phase and no trace window")
                elif candidate["anchor"] is not None or candidate["phase"] is not None:
                    error(cp, "only step interpretations have an anchor and phase")
                if kind == "trace" and candidate["window"] != "eventually_after_activation":
                    error(cp, "unsupported trace window; retain as unresolved instead")
                if kind != "trace" and candidate["window"] is not None:
                    error(cp, "only trace interpretations have a window")
                evidence = candidate["evidence"]
                if not isinstance(evidence, list) or supplied["sources"] and not evidence:
                    error(cp, "candidate needs citations when evidence is supplied")
                    continue
                for citation in evidence:
                    if (not isinstance(citation, dict) or set(citation) != {"source_id", "quote"}
                            or not text(citation["source_id"]) or not text(citation["quote"])
                            or " ".join(citation["quote"].split()) not in sources.get(citation["source_id"], "")):
                        error(cp, "citation not found in supplied evidence")
            if any(v in identifiers[:i] for i, v in enumerate(identifiers)):
                error(loc, "duplicate candidate ID")
            if status == "ambiguous" and any(v in meanings[:i] for i, v in enumerate(meanings)):
                error(loc, "ambiguous candidates must have distinct represented meanings, not just different prose")
        if len(seen) != len(sites) or set(seen) != set(sites):
            error("/interpretations", "every normative site must be accounted for exactly once")

    inspect()
    return {"status": "failed" if errors else "pass", "errors": errors,
            "semantic_correctness": "not_assessed", "effect_contracts": "not_generated",
            "plans": [decomposition(packet, s) for s in sites.values()]}


def compile_probe(output, packet, supplied, graph):
    """Try candidates under pre-existing effects/domains; never select an ambiguity.

    This output is an experimental profile, NOT a semantically approved profile.
    Event correspondence is explicit external input and is checked by the lowerer.
    No authored requirement_semantics are used as a fallback.
    """
    checked = audit(output, packet, supplied)
    # Never repair a candidate. A globally malformed/incomplete envelope blocks
    # all probing; a site-local error blocks that entire site, preserving others.
    if checked["status"] != "pass" and any(e["path"] in {"/", "/interpretations"} for e in checked["errors"]):
        return {"status": "blocked_by_candidate_audit", "audit": checked}
    rejected = {int(e["path"].split("/")[2]) for e in checked["errors"]}
    from executable_composition import lower
    from rfc9250_contract_profile import make_profile, MESSAGE_ID

    profile = make_profile(packet, include_message_id=True)
    profile["id"] += ".llm-candidate-probe"
    profile["requirement_semantics"] = []
    # Interface mapping is authored, disclosed, and not sent to the LLM.
    anchors = {(MESSAGE_ID, "/requirement/body/args/condition"): "send_query"}
    profile["assumptions"]["candidate_probe"] = (
        "LLM satisfaction candidates are hypotheses for this experiment, not verified RFC meanings. "
        "All domains, effects, event mapping, observations and scheduling remain authored. "
        "Only the supplied Message ID sending condition is mapped to send_query; no other event is guessed.")
    profile["candidate_provenance"] = {"source_s2_sha256": packet["source_s2_sha256"],
                                       "proposal": deepcopy(output), "semantic_correctness": "not_assessed"}
    for index, entry in enumerate(output["interpretations"]):
        if index in rejected:
            profile["requirement_semantics"].append({
                "unit_id": entry["unit_id"], "path": entry["path"], "status": "unresolved",
                "rejected_entry": deepcopy(entry),
                "unresolved": [e for e in checked["errors"]
                               if e["path"].split("/")[2] == str(index)]})
            continue
        decision = {"unit_id": entry["unit_id"], "path": entry["path"],
                    "status": entry["status"] if entry["status"] != "supported" else "unresolved",
                    "candidates": deepcopy(entry["candidates"]), "unresolved": deepcopy(entry["unresolved"])}
        if entry["status"] == "supported":
            candidate = entry["candidates"][0]
            kind = candidate["kind"]
            event = anchors.get((entry["unit_id"], candidate["anchor"])) if kind == "step" else None
            if kind == "administrative":
                decision["unresolved"] = ["Administrative validation is outside this runtime backend."]
            elif kind == "step" and event is None:
                decision["unresolved"] = ["Missing explicit source-anchor to semantic-event contract."]
            else:
                aid = "candidate:" + entry["unit_id"] + ":" + entry["path"]
                profile["assumptions"][aid] = {"rationale": candidate["rationale"],
                                               "assumptions": candidate["assumptions"],
                                               "evidence": candidate["evidence"]}
                decision.update(status="resolved", kind=kind, assumption_ids=["candidate_probe", aid])
                if kind == "trace":
                    decision["window"] = candidate["window"]
                if kind == "step":
                    decision.update(anchor=candidate["anchor"], phase=candidate["phase"], event=event)
        profile["requirement_semantics"].append(decision)
    results = []
    for unit in packet["units"]:
        uid = unit["semantic_unit_id"]
        isolated = deepcopy(profile)
        isolated["unit_ids"] = [uid]
        ir = lower(packet, isolated, graph)
        results.append({"unit_id": uid, "transition_ready": ir["transition_ready"],
                        "blockers": ir["blockers"], "source_check": ir["source_check"]["status"],
                        "constraints": ir["semantic_constraints"]})
    profile["unit_ids"] = [r["unit_id"] for r in results if r["transition_ready"]]
    for row in results:
        note = profile["scope_notes"].setdefault(row["unit_id"], {})
        if row["transition_ready"]:
            note.update(disposition="selected", reason="Candidate compiled under authored contracts in this experiment.", needed=[])
        elif note.get("disposition") != "excluded":
            note.update(disposition="deferred", reason="Candidate unresolved/rejected or a required contract is missing.")
    return {"status": "conditional_compile_probed_with_rejections" if rejected else "conditional_compile_probed",
            "audit": checked, "rejected_sites": sorted(rejected), "unit_results": results,
            "experimental_profile": profile,
            "boundary": "Executable candidates only under authored contracts; exclusions and all ambiguity retained. "
                        "No natural-language entailment or model-checking result is established by compilation."}
