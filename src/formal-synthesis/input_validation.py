"""S4 A -> B: validate saved finite S3 IR without exploration or synthesis.

The v2 execution convention is fixed here; missing policy is never inferred.
Source/contract checks use only the embedded packet, not external S2 files.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re

from composition_checks import check_lowering
from executable_contracts import Contracts, sha
from structured_input import index_unit


EXECUTION_CONTRACT = "s3-finite-v2"
BOUNDARY = ("Input compatibility and embedded contract consistency only; no Maude generation, "
            "transition equivalence, RFC correctness or security claim. Embedded provenance "
            "hashes are checked for consistency, not authenticated against external source files.")


class InputIssue(ValueError):
    def __init__(self, path, message, code="invalid_input", owner="S3"):
        self.issue = {"path": path, "code": code, "message": message, "return_to": owner}
        super().__init__(message)


def require(condition, path, message, code="invalid_input", owner="S3"):
    if not condition:
        raise InputIssue(path, message, code, owner)


def fields(value, specification, path):
    require(type(value) is dict, path, "Expected an object")
    for name, typ in specification.items():
        require(name in value, f"{path}/{name}", "Required field is missing", "missing_field")
        require(type(value[name]) is typ, f"{path}/{name}", f"Expected {typ.__name__}")


def unique(rows, key, path):
    result = {}
    for i, row in enumerate(rows):
        fields(row, {key: str}, f"{path}/{i}")
        identifier = row[key]
        require(identifier and identifier not in result, f"{path}/{i}/{key}",
                "Identity must be nonempty and unique", "duplicate_identity")
        result[identifier] = row
    return result


def digest(value):
    return hashlib.sha256(value).hexdigest()


def read_ir(path):
    """Read a single immutable snapshot, rejecting ambiguous/non-JSON values."""
    raw = Path(path).read_bytes()

    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise InputIssue("/", "Duplicate JSON key", "invalid_json")
            result[key] = value
        return result

    def constant(_):
        raise InputIssue("/", "Non-finite JSON number", "invalid_json")

    try:
        value = json.loads(raw, object_pairs_hook=pairs, parse_constant=constant)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise InputIssue("/", "Input is not valid UTF-8 JSON", "invalid_json") from exc
    return value, digest(raw)


def _validate(ir):
    fields(ir, {"representation": str, "schema_version": int}, "")
    require((ir["representation"], ir["schema_version"]) == ("finite_executable_composition", 2),
            "/schema_version", "Only finite_executable_composition schema 2 is supported",
            "unsupported_version", "S4")
    fields(ir, {
        "transition_ready": bool, "readiness_scope": str, "source_s2_sha256": str,
        "profile_sha256": str, "profile": dict, "source_input": dict, "source_check": dict,
        "connectivity": dict, "assumptions": dict, "blockers": list,
        "semantic_unresolved": list, "dependencies": list, "coverage": list,
        "out_of_scope": list, "operations": list, "obligations": list,
        "requirement_instances": list, "operation_occurrences": list,
        "temporal_constraints": list, "semantic_constraints": list, "environment": list,
    }, "")
    require(ir["readiness_scope"] == "selected_finite_profile", "/readiness_scope",
            "Unsupported readiness scope", "unsupported_semantics", "S4")
    require(ir["transition_ready"] is True, "/transition_ready", "S3 input is not ready", "unresolved")
    for name in ("blockers", "semantic_unresolved"):
        require(not ir[name], "/" + name, "Unresolved S3 dependencies remain", "unresolved")
    fields(ir["source_check"], {"status": str, "errors": list}, "/source_check")
    require(ir["source_check"]["status"] == "pass" and not ir["source_check"]["errors"],
            "/source_check", "S3 source check did not pass", "unresolved")
    fields(ir["connectivity"], {"gaps": list}, "/connectivity")
    for i, gap in enumerate(ir["connectivity"]["gaps"]):
        require(type(gap) is dict, f"/connectivity/gaps/{i}", "Expected a gap object")
        require(not gap.get("required"), f"/connectivity/gaps/{i}",
                "Required connection remains unresolved", "unresolved")

    profile, packet = ir["profile"], ir["source_input"]
    fields(profile, {
        "id": str, "source_s2_sha256": str, "unit_ids": list, "types": list,
        "objects": dict, "concepts": dict, "facts": dict, "initial_facts": list,
        "history_facts": list, "definitions": list, "events": list, "assumptions": dict,
        "activation_policy": str, "allow_idle": bool, "model_role": str,
        "requirement_semantics": list,
    }, "/profile")
    require(profile["model_role"] in {"normative", "monitor"}, "/profile/model_role",
            "Constraint mode must be explicit: normative or monitor", "unsupported_semantics", "S4")
    require(profile["activation_policy"] == "once_per_ground_requirement", "/profile/activation_policy",
            "Unsupported obligation activation policy", "unsupported_semantics", "S4")
    fields(packet, {"source_s2_sha256": str, "source_graph_sha256": str, "units": list,
                    "sources": list, "nodes": list, "bindings": list, "roots": list}, "/source_input")
    for path, value in (("/source_s2_sha256", ir["source_s2_sha256"]),
                        ("/source_input/source_graph_sha256", packet["source_graph_sha256"])):
        require(re.fullmatch(r"[0-9a-f]{64}", value), path, "Expected a SHA-256 digest")
    require(ir["source_s2_sha256"] == packet["source_s2_sha256"] == profile["source_s2_sha256"],
            "/source_s2_sha256", "S2 snapshot identifiers disagree", "snapshot_mismatch")
    require(ir["profile_sha256"] == sha(profile), "/profile_sha256",
            "Profile content differs from its pinned hash", "snapshot_mismatch")
    require(profile["assumptions"] and ir["assumptions"] == profile["assumptions"],
            "/assumptions", "Explicit profile assumptions must be preserved")
    require(all(isinstance(k, str) and isinstance(v, str) and v.strip()
                for k, v in profile["assumptions"].items()), "/assumptions", "Expected named nonempty assumptions")
    require(profile["types"] and all(type(t) is str and t for t in profile["types"])
            and len(set(profile["types"])) == len(profile["types"]), "/profile/types", "Invalid nominal types")
    require(profile["objects"], "/profile/objects", "Finite object domain must not be empty")
    for name, obj in profile["objects"].items():
        fields(obj, {"type": str, "fields": dict}, f"/profile/objects/{name}")
        require(obj["type"] in profile["types"], f"/profile/objects/{name}/type", "Unknown nominal type")
    for name, sig in profile["facts"].items():
        require(type(sig) is list and all(type(t) is str and t in
                profile["types"] + ["Scalar", "String", "Bool", "Int"] for t in sig),
                f"/profile/facts/{name}", "Invalid fact signature")

    units = unique(packet["units"], "semantic_unit_id", "/source_input/units")
    require(len(packet["roots"]) == len(units), "/source_input/roots", "Missing source expression roots")
    indices = []
    for unit, root in zip(packet["units"], packet["roots"]):
        require(type(root) is str and root.endswith("n0"), "/source_input/roots", "Invalid source root")
        indices.append(index_unit(unit, root[:-2]))
    for key in ("nodes", "bindings"):
        require(packet[key] == [row for index in indices for row in index[key]],
                "/source_input/" + key, "Saved scope index differs from its source expressions", "contract_mismatch")
        unique(packet[key], "id", "/source_input/" + key)
    selected = profile["unit_ids"]
    require(selected and all(type(u) is str and u in units for u in selected)
            and len(selected) == len(set(selected)), "/profile/unit_ids", "Invalid selected source units")
    coverage = unique(ir["coverage"], "unit_id", "/coverage")
    require(set(coverage) == set(selected) and all(x.get("status") == "lowered_under_profile"
            for x in coverage.values()), "/coverage", "Selected units must all be accounted for")
    require(sorted(ir["out_of_scope"]) == sorted(set(units) - set(selected)),
            "/out_of_scope", "Scope exclusions do not match the supplied input")
    sources = unique(packet["sources"], "source_id", "/source_input/sources")
    for source in sources.values():
        fields(source, {"text": str}, "/source_input/sources")
    contracts = Contracts(profile, packet, {"blocks": [
        {"id": key, "text": row["text"]} for key, row in sources.items()]})
    for concept in profile["concepts"]:
        contracts.domain(concept)

    definitions = unique(profile["definitions"], "id", "/profile/definitions")
    operations = unique(ir["operations"], "id", "/operations")
    duties = unique(ir["obligations"], "id", "/obligations")
    unique(ir["environment"], "id", "/environment")
    unique(ir["semantic_constraints"], "id", "/semantic_constraints")
    unique(ir["operation_occurrences"], "id", "/operation_occurrences")
    for i, dep in enumerate(ir["dependencies"]):
        require(type(dep) is dict and dep.get("status") == "resolved_under_profile"
                and dep.get("resolution") in definitions, f"/dependencies/{i}",
                "Dependency has no resolved contract", "unresolved")

    def boolean(value, path):
        require(contracts.boolean(value, {}) == value, path, "Expected a grounded Boolean expression")

    def task(value, path):
        require(type(value) is dict and len(value) == 1, path, "Invalid task tree")
        key, item = next(iter(value.items()))
        if key == "action":
            require(type(item) is str and item in operations, path, "Unknown task operation")
        elif key in {"all", "any"}:
            require(type(item) is list, path, "Expected task list")
            for i, child in enumerate(item):
                task(child, f"{path}/{key}/{i}")
        else:
            require(key == "constraint" and item is True, path, "Unsupported task")

    for i, op in enumerate(ir["operations"]):
        path = f"/operations/{i}"
        fields(op, {"contract": str, "arguments": dict, "add": list, "delete": list,
                    "enablement": dict, "sources": list, "temporal_guards": list,
                    "capability": bool, "realization_capability": bool}, path)
        require(op["contract"] in definitions, path + "/contract", "Unknown operation contract")
        boolean(op["guard"], path + "/guard")
        require(contracts.effects(op, {}) == {k: op[k] for k in ("add", "delete")},
                path, "Expected grounded effects")
        fields(op["enablement"], {k: list for k in
               ("pending_requirements", "contract_capabilities", "realization_contexts")}, path + "/enablement")
        for refs in op["enablement"].values():
            require(all(type(ref) is str and ref in duties for ref in refs), path + "/enablement",
                    "Unknown enabling requirement")
    for i, duty in enumerate(ir["obligations"]):
        path = f"/obligations/{i}"
        require(duty.get("kind") in {"duty", "boundary_context", "constraint_context"}, path, "Unknown duty kind")
        boolean(duty["activation"], path + "/activation")
        task(duty["task"], path + "/task")
    for i, gate in enumerate(ir["temporal_constraints"]):
        path = f"/temporal_constraints/{i}"
        require(gate["operation"] in operations and gate["duty"] in duties, path, "Unknown gate reference")
        boolean(gate["condition"], path + "/condition")
        require(type(gate["branch_witnesses"]) is list, path, "Expected branch witnesses")
        for witnesses in gate["branch_witnesses"]:
            require(type(witnesses) is list and all(w in operations for w in witnesses), path,
                    "Unknown branch witness")
    expected_events = [{"id": e["id"], "guard": contracts.boolean(e["guard"], {}),
                        **contracts.effects(e, {}),
                        **({"semantic_event": e["semantic_event"]} if "semantic_event" in e else {})}
                       for e in profile["events"]]
    require(ir["environment"] == expected_events, "/environment",
            "Environment differs from the explicit profile", "contract_mismatch")
    # Recheck the saved artifact; never trust a cached `source_check: pass`.
    checked = check_lowering(ir, contracts)
    require(checked["status"] == "pass", "/source_check",
            "Embedded source/contract consistency failed: " +
            ", ".join(sorted({e["kind"] for e in checked["errors"]})), "contract_mismatch")
    dependency_keys = ("kind", "symbol", "source", "status", "resolution")
    actual = [{k: d[k] for k in dependency_keys} for d in contracts.dependencies.values()]
    saved = [{k: d[k] for k in dependency_keys} for d in ir["dependencies"]]
    require(sorted(map(sha, actual)) == sorted(map(sha, saved)), "/dependencies",
            "Saved dependencies differ from the resolved source calls", "contract_mismatch")
    return {
        "profile_id": profile["id"], "model_role": profile["model_role"],
        "activation_policy": profile["activation_policy"], "allow_idle": profile["allow_idle"],
        "event_policy": "once_per_declared_event_id", "step_policy": "atomic_effects_then_activation",
        "selected_units": selected, "out_of_scope": ir["out_of_scope"],
        "counts": {"objects": len(profile["objects"]), "initial_facts": len(profile["initial_facts"]),
                   "operations": len(operations), "obligations": len(duties),
                   "environment_events": len(ir["environment"]), "constraints": len(ir["semantic_constraints"])},
        "assumptions": profile["assumptions"],
        "connectivity_gaps": ir["connectivity"]["gaps"],
    }


def validate_input(ir):
    """Return an admission report; never alter the supplied IR or infer semantics."""
    report = {"stage": "S4", "step": "input_check", "status": "blocked",
              "execution_contract": EXECUTION_CONTRACT, "issues": [],
              "generation_status": "not_requested", "boundary": BOUNDARY}
    try:
        json.dumps(ir, allow_nan=False)
        report["executable_ir_sha256"] = sha(ir)
        report["input_summary"] = _validate(ir)
        report["status"] = "input_validated"
    except InputIssue as exc:
        report["issues"].append(exc.issue)
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, RecursionError):
        # Malformed nested inputs must block, not crash or receive default meanings.
        report["issues"].append({"path": "/", "code": "invalid_contract_structure",
                                 "message": "Malformed or incompatible embedded contract/source structure",
                                 "return_to": "S3"})
    return report
