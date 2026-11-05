"""Typed, finite interface contracts. Retrieval is evidence, never approval.

Profiles are explicit model interpretations, not facts inferred from call names.
Only the small data expression language below is executable; no eval or Maude
fragments are accepted from profiles or model proposals.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


class DependencyError(ValueError):
    def __init__(self, kind, symbol, message, details=None):
        super().__init__(message)
        self.kind, self.symbol = kind, symbol
        self.details = details or {}


class Contracts:
    def __init__(self, profile, packet, graph):
        self.profile, self.packet = profile, packet
        if profile["source_s2_sha256"] != packet["source_s2_sha256"]:
            raise ValueError("contract profile is pinned to a different S2 snapshot")
        if profile["activation_policy"] != "once_per_ground_requirement":
            raise ValueError("unsupported activation policy")
        if not profile["assumptions"]:
            raise ValueError("finite abstraction assumptions must be explicit")
        self.objects = profile["objects"]
        self.concepts = profile["concepts"]
        self.facts = profile["facts"]
        self.definitions = profile["definitions"]
        self.blocks = {b["id"]: b["text"] for b in graph["blocks"]}
        self.dependencies = {}
        self.used = set()
        definition_ids = [d["id"] for d in self.definitions]
        if len(definition_ids) != len(set(definition_ids)):
            raise ValueError("contract definition IDs must be unique")
        if not set(profile.get("history_facts", [])) <= self.facts.keys():
            raise ValueError("unknown historical observation predicate")
        for identifier, obj in self.objects.items():
            if not isinstance(identifier, str) or obj["type"] not in profile["types"]:
                raise ValueError("object has an unknown nominal type")
        self.locations = {}
        used_locations = set()
        for entry in profile.get("field_locations", []):
            key = (entry["owner"], entry["field"])
            target = entry["location"]
            if (key in self.locations or target in used_locations
                    or entry["owner"] not in self.objects or target not in self.objects):
                raise ValueError("field locations require unique owners/fields and distinct declared targets")
            self.locations[key] = target
            used_locations.add(target)
        for fact in profile["initial_facts"]:
            self.check_fact(fact)
        ids = [e["id"] for e in profile["events"]]
        if len(ids) != len(set(ids)):
            raise ValueError("environment event occurrences need unique IDs")
        for event in profile["events"]:
            self.boolean(event["guard"], {})
            self.effects(event, {})

    def compatible(self, value, expected):
        if expected == "Scalar":
            return type(value) in (str, int, bool) or value is None
        if expected == "String":
            return isinstance(value, str)
        if expected == "Bool":
            return type(value) is bool
        if expected == "Int":
            return type(value) is int
        return (isinstance(value, str) and value in self.objects
                and self.objects[value]["type"] == expected)

    def domain(self, concept):
        if concept not in self.concepts:
            raise DependencyError("type", concept, "source concept has no nominal type mapping")
        typ = self.concepts[concept]
        if typ not in self.profile["types"]:
            raise ValueError("concept mapping names an unknown type")
        result = [key for key, obj in self.objects.items() if obj["type"] == typ]
        if not result:
            raise DependencyError("domain", concept, "empty domains cannot establish coverage")
        return result

    def field(self, owner, field):
        if owner not in self.objects or field not in self.objects[owner]["fields"]:
            raise DependencyError("field", field, "static field interpretation is missing")
        return self.objects[owner]["fields"][field]

    def field_location(self, owner, name):
        if (owner, name) not in self.locations:
            raise DependencyError("field_location", name, "writable field location is missing",
                                  {"owner": owner, "field": name})
        return self.locations[owner, name]

    def check_fact(self, fact):
        if (not isinstance(fact, (list, tuple)) or not fact
                or fact[0] not in self.facts):
            raise ValueError("unknown fact predicate")
        sig = self.facts[fact[0]]
        if len(sig) != len(fact) - 1 or not all(
                self.compatible(value, typ) for value, typ in zip(fact[1:], sig)):
            raise ValueError("fact arguments violate nominal types")

    def ground(self, value, arguments):
        """Instantiate a typed predicate template, retaining dynamic fact tests."""
        if not isinstance(value, dict):
            if type(value) not in (str, int, bool) and value is not None:
                raise ValueError("expression must be a scalar or a single-key operator")
            return value
        if len(value) != 1:
            raise ValueError("expression needs exactly one operator")
        op, arg = next(iter(value.items()))
        if op == "arg":
            if arg not in arguments:
                raise ValueError("unbound contract argument")
            return arguments[arg]
        if op == "field":
            owner = self.ground(arg[0], arguments)
            return self.field(owner, arg[1])
        if op == "fact":
            fact = [arg[0]] + [self.ground(a, arguments) for a in arg[1:]]
            self.check_fact(fact)
            return {"fact": fact}
        if op in {"all", "any", "eq"}:
            if not isinstance(arg, list) or (op == "eq" and len(arg) != 2):
                raise ValueError("invalid boolean expression arguments")
            return {op: [self.ground(a, arguments) for a in arg]}
        if op == "not":
            return {"not": self.ground(arg, arguments)}
        raise ValueError("unknown contract expression operator")

    def effects(self, definition, arguments):
        result = {}
        for key in ("add", "delete"):
            result[key] = []
            for atom in definition[key]:
                fact = [atom[0]] + [self.ground(a, arguments) for a in atom[1:]]
                self.check_fact(fact)
                result[key].append(fact)
        conflicts = {tuple(f) for f in result["add"]} & {tuple(f) for f in result["delete"]}
        if conflicts:
            raise DependencyError(
                "effect_conflict", definition.get("id", "anonymous"),
                "conflicting simultaneous effects",
                {"locations": sorted(map(list, conflicts)), "arguments": arguments,
                 "evidence": definition.get("evidence", []),
                 "assumption_ids": definition.get("assumption_ids", [])})
        if any(f[0] in self.profile.get("history_facts", []) for f in result["delete"]):
            raise ValueError("persistent history cannot be erased by a current-state update")
        return result

    def boolean(self, template, arguments):
        result = self.ground(template, arguments)
        def check(expr):
            if type(expr) is bool:
                return
            if not isinstance(expr, dict):
                raise ValueError("a guard or predicate must have Boolean type")
            op, value = next(iter(expr.items()))
            if op in {"fact", "eq"}:
                return
            if op in {"all", "any"}:
                for item in value:
                    check(item)
                return
            if op == "not":
                check(value)
                return
            raise ValueError("non-Boolean operator")
        check(result)
        return result

    def retrieve(self, symbol, source_ids):
        """Deterministic bounded search of the pinned graph, with exact excerpts."""
        terms = set(re.findall(r"[a-z0-9]+", symbol.lower().replace("_", " ")))
        matches = []
        for key, text in self.blocks.items():
            words = set(re.findall(r"[a-z0-9]+", text.lower()))
            score = len(words & terms)
            if score:
                matches.append((score + (2 if key in source_ids else 0), key, text))
        return [{"source_id": key, "quote": text[:900], "score": score}
                for score, key, text in sorted(matches, key=lambda x: (-x[0], x[1]))[:4]]

    def resolve(self, name, source_ref):
        """Resolve meaning before interpreting roles such as a writable field."""
        key = sha(source_ref)
        if key not in self.dependencies:
            matches = [d for d in self.definitions if d["source_call"] == name]
            task = {"kind": "call_contract", "symbol": name, "source": source_ref,
                    "retrieval": self.retrieve(name, source_ref["evidence_ids"]),
                    "status": "blocked", "resolution": None}
            self.dependencies[key] = task
            if len(matches) != 1:
                task["reason"] = "missing_contract" if not matches else "ambiguous_contract"
                task["candidates"] = [
                    {"id": d["id"], "signature": d["signature"], "evidence": d["evidence"]}
                    for d in matches
                ]
            else:
                definition = matches[0]
                modes = definition.get("argument_modes", {})
                if (not set(modes) <= definition["signature"].keys()
                        or any(m not in {"value", "field_reference"} for m in modes.values())):
                    raise ValueError("unsupported contract argument interpretation")
                if not definition["evidence"]:
                    raise ValueError("a source call contract requires source evidence")
                for evidence in definition["evidence"]:
                    quote = " ".join(evidence["quote"].split())
                    if not quote or quote not in " ".join(
                            self.blocks.get(evidence["source_id"], "").split()):
                        raise ValueError("contract citation is not in the pinned graph")
                if not definition["assumption_ids"] or not set(
                        definition["assumption_ids"]) <= self.profile["assumptions"].keys():
                    raise ValueError("operation interpretations need explicit model assumptions")
                task.update(status="resolved_under_profile", resolution=definition["id"],
                            evidence=definition["evidence"],
                            assumption_ids=definition["assumption_ids"])
        task = self.dependencies[key]
        if task["status"] == "blocked":
            raise DependencyError("call_contract", name, task["reason"])
        definition = next(d for d in self.definitions if d["id"] == task["resolution"])
        return definition

    def require(self, name, source_ref, arguments):
        definition = self.resolve(name, source_ref)
        if (set(arguments) != set(definition["signature"]) or not all(
                self.compatible(arguments[k], typ) for k, typ in definition["signature"].items())):
            raise DependencyError("signature", name, "call argument names or types differ")
        if any(arguments.get(k) != v for k, v in definition.get("fixed_arguments", {}).items()):
            raise DependencyError("literal", name, "call literal differs from contract meaning")
        self.used.add(definition["id"])
        return definition


def evaluate(expr, facts):
    if not isinstance(expr, dict):
        return expr
    op, value = next(iter(expr.items()))
    if op == "fact":
        return tuple(value) in facts
    if op == "all":
        return all(evaluate(x, facts) for x in value)
    if op == "any":
        return any(evaluate(x, facts) for x in value)
    if op == "not":
        return not evaluate(value, facts)
    if op == "eq":
        left, right = evaluate(value[0], facts), evaluate(value[1], facts)
        return type(left) is type(right) and left == right
    raise ValueError("non-ground expression")


def load_graph(s2_path, packet, graph_path=None):
    payload = json.loads(Path(s2_path).read_text())
    path = Path(graph_path or payload["source_graph"])
    if not path.is_absolute():
        path = Path(s2_path).parent / path
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != packet["source_graph_sha256"]:
        raise ValueError("retrieval graph differs from pinned input")
    return json.loads(raw)
