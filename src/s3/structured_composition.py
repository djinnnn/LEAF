"""Structured S2 -> source-preserving composition proposals.

No generated annotation becomes a confirmed Registry definition or an executable
transition. Scope and normative structure belong to the immutable input view.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import time

from llm_backend import LLMMessage
from json_output import read_json
from composition_input import compact_input

_PROMPTS = Path(__file__).with_name("prompts")
CATEGORIES = {"action", "event", "state_predicate", "history_predicate",
              "relation", "term", "unresolved"}
LINK_KINDS = {"same_meaning", "corresponds", "same_occurrence", "constrains",
              "precedes", "requires_later", "alternative", "changes_applicability",
              "conflicts", "entails"}


def validate_links(links, packet):
    if not isinstance(links, list):
        raise ValueError("relations must be a list")
    nodes = {n["id"]: n for n in packet["nodes"]}
    node_ids = set(nodes)
    binding_ids = {b["id"] for b in packet["bindings"]}
    sources = {s["source_id"]: " ".join(s["text"].split()) for s in packet["sources"]}
    seen = set()
    for link in links:
        if (not isinstance(link, dict)
                or set(link) != {"id", "kind", "participants", "status", "scope", "meaning", "evidence"}
                or not isinstance(link["id"], str) or not link["id"].strip()
                or link["id"] in seen or link["kind"] not in LINK_KINDS
                or link["status"] not in {"supported", "candidate", "unresolved"}):
            raise ValueError("invalid relation identity or kind")
        seen.add(link["id"])
        participants = link["participants"]
        if (not isinstance(participants, list) or len(participants) < 2
                or len(participants) != len(set(participants))
                or not set(participants) <= node_ids | binding_ids):
            raise ValueError("relation must refer to distinct existing expressions or bindings")
        if not all(isinstance(link[k], str) and link[k].strip() for k in ("scope", "meaning")):
            raise ValueError("relation needs scope and meaning")
        # A pure before/only_after subtree supplies precedence, not a positive
        # eventual-action duty. Independent positive evidence must have its own
        # participant outside that temporal subtree, then undergo semantic review.
        if link["kind"] == "requires_later" and set(participants) <= node_ids:
            common = set.intersection(*(
                set(nodes[p]["ancestors"]) | {p} for p in participants))
            if any(nodes[p]["kind"] == "op"
                   and nodes[p]["name"] in {"before", "only_after"} for p in common):
                raise ValueError("temporal prerequisite alone cannot support requires_later")
        if not isinstance(link["evidence"], list):
            raise ValueError("relation evidence must be a list")
        if link["status"] == "supported" and not link["evidence"]:
            raise ValueError("supported relation needs source evidence")
        for citation in link["evidence"]:
            if (not isinstance(citation, dict) or set(citation) != {"source_id", "quote"}
                    or not all(isinstance(citation[k], str) for k in ("source_id", "quote"))):
                raise ValueError("invalid relation evidence")
            quote = " ".join(citation["quote"].split())
            if not quote or quote not in sources.get(citation["source_id"], ""):
                raise ValueError("relation quote not in supplied source")


def validate_composition(output: dict, packet: dict) -> None:
    if (not isinstance(output, dict)
            or set(output) != {"annotations", "links", "behaviors", "coverage", "unresolved"}
            or not all(isinstance(value, list) for value in output.values())):
        raise ValueError("invalid composition envelope")
    nodes = {n["id"]: n for n in packet["nodes"]}
    calls = {key for key, n in nodes.items() if n["kind"] == "call"}
    annotations = {}
    for item in output["annotations"]:
        if (set(item) != {"node", "category", "meaning"} or item["node"] not in calls
                or item["node"] in annotations or item["category"] not in CATEGORIES
                or not isinstance(item["meaning"], str) or not item["meaning"].strip()):
            raise ValueError("invalid call annotation")
        annotations[item["node"]] = item
    if set(annotations) != calls:
        raise ValueError("every call occurrence needs an annotation")
    validate_links(output["links"], packet)
    targets = {link["id"] for link in output["links"]}
    operations = set()
    for behavior in output["behaviors"]:
        if set(behavior) != {"id", "operation", "constraint_refs", "unresolved"}:
            raise ValueError("invalid behavior proposal")
        key, operation = behavior["id"], behavior["operation"]
        if (not isinstance(key, str) or not key.strip() or key in targets
                or operation not in calls or operation in operations):
            raise ValueError("invalid or duplicate behavior operation")
        if annotations[operation]["category"] != "action":
            raise ValueError("behavior requires an action interpretation")
        # Nested action descriptions in purpose/capability arguments and
        # predicates inside applicability/context are not independent steps.
        row = nodes[operation]
        chain = [nodes[i] for i in row["ancestors"]]
        norm = next((i for i, n in enumerate(chain)
                     if n["kind"] == "op" and n["name"] == "norm"), None)
        if norm is None or any(n["kind"] == "call" for n in chain[norm + 1:]):
            raise ValueError("behavior is not a normative body occurrence")
        for ancestor in chain[norm + 1:]:
            tail = row["path"][len(ancestor["path"]):]
            if ((ancestor["kind"] == "op" and (
                    (ancestor["name"] == "when" and tail.startswith("/args/condition"))
                    or (ancestor["name"] == "requires" and tail.startswith("/args/condition"))
                    or (ancestor["name"] == "only_after" and tail.startswith("/args/event"))))
                    or (ancestor["kind"] == "scope" and tail.startswith("/context"))
                    or (ancestor["kind"] == "quantify" and tail.startswith("/restriction"))):
                raise ValueError("condition or observation cannot be emitted as a behavior")
        if (not isinstance(behavior["constraint_refs"], list)
                or not set(behavior["constraint_refs"]) <= nodes.keys()):
            raise ValueError("unknown behavior constraint")
        _gaps(behavior["unresolved"])
        operations.add(operation)
        targets.add(key)
    unit_ids = {u["semantic_unit_id"] for u in packet["units"]}
    covered = set()
    for item in output["coverage"]:
        if (set(item) != {"unit_id", "disposition", "targets", "residual"}
                or item["unit_id"] not in unit_ids or item["unit_id"] in covered
                or item["disposition"] not in {"partial", "constraint", "administrative", "deferred"}
                or not isinstance(item["targets"], list)
                or not set(item["targets"]) <= targets
                or not isinstance(item["residual"], str) or not item["residual"].strip()):
            raise ValueError("invalid coverage entry")
        covered.add(item["unit_id"])
    if covered != unit_ids:
        raise ValueError("coverage must account for each selected root")
    _gaps(output["unresolved"])


def _gaps(value):
    if not isinstance(value, list) or any(not isinstance(x, str) or not x.strip() for x in value):
        raise ValueError("unresolved must be a list of nonempty strings")


def compose_structured(packet, backend, *, strategy="relations_first", trace,
                       checkpoint=lambda: None, max_repairs=1):
    if strategy not in {"direct", "relations_first"}:
        raise ValueError("unknown composition strategy")
    if type(max_repairs) is not int or not 0 <= max_repairs <= 2:
        raise ValueError("max_repairs must be between zero and two")
    model_input = compact_input(packet)

    def request(stage, data):
        prompt = (_PROMPTS / (stage + ".txt")).read_text(encoding="utf-8")
        serialized = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        record = {"stage": stage, "status": "requesting",
                  "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
                  "request_sha256": hashlib.sha256((prompt + "\n" + serialized).encode()).hexdigest(),
                  "prompt": prompt, "input": data, "input_serialization": "compact_json_v1",
                  "input_size": {"characters": len(serialized), "utf8_bytes": len(serialized.encode("utf-8"))}}
        trace.append(record)
        checkpoint()
        started = time.monotonic()
        response = backend.generate([LLMMessage("system", prompt), LLMMessage("user", serialized)])
        record.update(status="received", model=response.model, elapsed_seconds=round(time.monotonic()-started, 3))
        # Never serialize a configured credential if a provider unexpectedly echoes it.
        secret = getattr(backend, "_api_key", None)
        if secret and secret in (response.content or ""):
            record["status"] = "rejected_sensitive_response"
            checkpoint()
            raise ValueError("provider response contains a credential")
        record["content"] = response.content
        usage = response.metadata.get("usage")
        if isinstance(usage, dict):
            record["usage"] = {k: v for k, v in usage.items()
                               if k in {"prompt_tokens", "completion_tokens", "total_tokens"}
                               and type(v) is int}
        checkpoint()
        if response.tool_calls:
            raise ValueError("expected composition JSON, not tool calls")
        result = read_json(response.content)
        return result

    def checked_request(stage, data, validate):
        current = data
        for attempt in range(max_repairs + 1):
            result = request(stage, current)
            try:
                validate(result)
            except (ValueError, KeyError, TypeError) as error:
                trace[-1]["status"] = "invalid"
                # Fixed validator diagnostics, never a provider error body.
                diagnostic = str(error) if isinstance(error, ValueError) else "Malformed output structure."
                trace[-1]["validation_error"] = diagnostic
                checkpoint()
                if attempt == max_repairs:
                    raise
                current = {"original_input": data, "repair_request": {
                    "candidate": result, "diagnostic": diagnostic,
                    "instruction": "Recheck sources and return a complete corrected result. "
                                   "Keep genuine unknowns; do not invent semantics to pass validation."}}
                continue
            trace[-1]["status"] = "validated"
            checkpoint()
            return result

    proposals = None
    if strategy == "relations_first":
        def check_relations(result):
            if set(result) != {"links", "unresolved"}:
                raise ValueError("invalid relation proposal envelope")
            validate_links(result["links"], packet)
            _gaps(result["unresolved"])
        proposals = checked_request("structured_relations", model_input, check_relations)
    output = checked_request("structured_composition",
                             {"input": model_input, "relation_proposals": proposals},
                             lambda value: validate_composition(value, packet))
    # Source scopes and group operators are inherited mechanically, never recreated
    # by the model. Norms remain attached to their complete original compounds.
    contexts = {n["id"]: {"path": n["path"], "ancestors": n["ancestors"],
                          "environment": n["environment"]} for n in packet["nodes"]}
    return {
        "proposal": output, "inherited_contexts": contexts,
        "transition_ready": False,
        "readiness_reasons": [
            "This phase produces interpretations and relation/behavior proposals.",
            "Operation effects, observation mappings and lifecycle contracts are not validated.",
            "Structural acceptance and root accounting do not establish semantic satisfaction.",
        ],
    }
