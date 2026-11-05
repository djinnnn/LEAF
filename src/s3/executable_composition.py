"""Lower scoped requirements through explicit contracts into a finite S3 IR."""
from __future__ import annotations

from copy import deepcopy
from itertools import product

from executable_contracts import Contracts, DependencyError, sha
from constraint_composition import compose
from satisfaction_semantics import interpretation, boundary_constraint, constraints


def actions(task):
    if "action" in task:
        return {task["action"]}
    return set().union(*(actions(t) for t in task.get("all", task.get("any", []))))


def satisfied(task, done):
    if "action" in task:
        return task["action"] in done
    if "all" in task:
        return all(satisfied(t, done) for t in task["all"])
    if "any" in task:
        return any(satisfied(t, done) for t in task["any"])
    return task == {"constraint": True}


def enabled_actions(task, done):
    """A completed choice does not authorize its unchosen siblings."""
    if satisfied(task, done):
        return set()
    if "action" in task:
        return {task["action"]}
    return set().union(*(enabled_actions(t, done)
                         for t in task.get("all", task.get("any", []))))


class Lowerer:
    def __init__(self, packet, contracts):
        self.packet, self.contracts = packet, contracts
        self.rules, self.duties, self.gates = {}, [], []
        self.occurrences = []
        self.rows = {(n["unit_id"], n["path"]): n for n in packet["nodes"]}
        self.bindings = {(b["unit_id"], b["path"]): b for b in packet["bindings"]}

    def source(self, unit, path):
        return {"source_s2_sha256": self.packet["source_s2_sha256"],
                "unit_id": unit["semantic_unit_id"], "path": path,
                "evidence_ids": sorted({e["source_id"] for e in unit["evidence"]})}

    def expr(self, node, env, unit, path):
        kind = node["kind"]
        if kind == "ref":
            return env[node["name"]]
        if kind == "value":
            return node["value"]
        if kind == "field":
            owner = self.expr(node["owner"], env, unit, path + "/owner")
            return self.contracts.field(owner, node["name"])
        if kind == "call":
            definition, args = self.call(node, env, unit, path)
            if definition["kind"] != "predicate":
                raise DependencyError("interpretation", node["name"], "condition is not a predicate")
            return self.contracts.boolean(definition["expression"], args)
        if kind == "op":
            name, args = node["name"], node["args"]
            if name in {"all", "any"}:
                return {name: [self.expr(v, env, unit, f"{path}/args/items/{i}")
                               for i, v in enumerate(args["items"])]}
            if name == "not":
                return {"not": self.expr(args["body"], env, unit, path + "/args/body")}
        if kind == "quantify":
            name = node["variable"]["name"]
            rows = []
            for value in self.contracts.domain(node["variable"]["concept"]):
                local = {**env, name: value}
                restriction = self.expr(node["restriction"], local, unit, path + "/restriction")
                body = self.expr(node["body"], local, unit, path + "/body")
                rows.append({"all": [restriction, body]} if node["quantifier"] == "exists"
                            else {"any": [{"not": restriction}, body]})
            return {"any" if node["quantifier"] == "exists" else "all": rows}
        raise DependencyError("operator", node.get("name", kind), "unsupported condition semantics")

    def call(self, node, env, unit, path):
        definition = self.contracts.resolve(node["name"], self.source(unit, path))
        args = {}
        for role, value in node["args"].items():
            if isinstance(value, list):
                raise DependencyError("argument", role, "list argument contract is not implemented")
            token = role.replace("~", "~0").replace("/", "~1")
            if definition.get("argument_modes", {}).get(role) == "field_reference":
                if value["kind"] != "field":
                    raise DependencyError("argument_mode", role, "field_reference requires a source field expression")
                owner = self.expr(value["owner"], env, unit, path + "/args/" + token + "/owner")
                args[role] = self.contracts.field_location(owner, value["name"])
            else:
                args[role] = self.expr(value, env, unit, path + "/args/" + token)
        return self.contracts.require(node["name"], self.source(unit, path), args), args

    def operation(self, node, env, unit, path, duty_id, mode):
        definition, args = self.call(node, env, unit, path)
        if definition["kind"] != "operation":
            raise DependencyError("interpretation", node["name"], "body needs an operation contract")
        key = "op-" + sha([definition["id"], args])[:20]
        record = {
            "id": key, "contract": definition["id"], "arguments": args,
            "guard": self.contracts.boolean(definition["guard"], args),
            **self.contracts.effects(definition, args),
            "sources": [], "duty_origins": [], "permitted_origins": [],
            "capability": definition.get("constraint_capability", False),
            "realization_capability": definition.get("realization_capability", False),
            "effect_basis": {"contract": definition["id"], "evidence": definition["evidence"],
                             "assumption_ids": definition["assumption_ids"]},
        }
        if any(type(record[k]) is not bool for k in ("capability", "realization_capability")):
            raise ValueError("operation capabilities must be Boolean")
        previous = self.rules.setdefault(key, record)
        source = self.source(unit, path)
        if source not in previous["sources"]:
            previous["sources"].append(source)
        origins = previous["duty_origins" if mode == "duty" else "permitted_origins"]
        if duty_id not in origins:
            origins.append(duty_id)
        self.occurrences.append({
            "id": "occ-" + sha([source, duty_id, key])[:20],
            "operation": key, "context": duty_id, "mode": mode, "source": source,
            "arguments": args,
        })
        return key

    def task(self, node, env, unit, path, duty_id, mode="duty"):
        if node["kind"] == "call":
            return {"action": self.operation(node, env, unit, path, duty_id, mode)}
        if node["kind"] != "op":
            raise DependencyError("operator", node["kind"], "unsupported normative body")
        name, args = node["name"], node["args"]
        if name in {"all", "any"}:
            children = []
            for i, child in enumerate(args["items"]):
                first_gate = len(self.gates)
                part = self.task(child, env, unit, f"{path}/args/items/{i}", duty_id, mode)
                children.append(part)
                if name == "any":
                    if not actions(part):
                        raise DependencyError("choice", name, "constraint-only choice needs interpretation")
                    for gate in self.gates[first_gate:]:
                        gate["branch_witnesses"].append(sorted(actions(part)))
            if name == "any" and any(actions(a) & actions(b)
                                     for i, a in enumerate(children) for b in children[i + 1:]):
                raise DependencyError("choice", name, "overlapping action branches need a choice contract")
            return {name: children}
        if name == "only_after" and args["body"]["kind"] == "call":
            key = self.operation(args["body"], env, unit, path + "/args/body", duty_id, "permitted")
            event = self.expr(args["event"], env, unit, path + "/args/event")
            self.gates.append({"operation": key, "condition": event, "duty": duty_id,
                               "branch_witnesses": [], "source": self.source(unit, path),
                               "condition_source": self.source(unit, path + "/args/event")})
            # Necessary order is not an eventual processing obligation.
            return {"constraint": True}
        raise DependencyError("operator", name, "normative operator requires an executable contract")

    def walk(self, node, env, substitution, guards, unit, path="/requirement", guard_sources=None):
        guard_sources = guard_sources or []
        kind = node["kind"]
        uid = unit["semantic_unit_id"]
        if kind == "scope":
            names = list(node["bindings"])
            for values in product(*(self.contracts.domain(node["bindings"][n]) for n in names)):
                local, sub = dict(env), dict(substitution)
                for name, value in zip(names, values):
                    local[name] = value
                    token = name.replace("~", "~0").replace("/", "~1")
                    binding = self.bindings[uid, path + "/bindings/" + token]
                    sub[binding["id"]] = value
                contexts = [self.expr(n, local, unit, f"{path}/context/{i}")
                            for i, n in enumerate(node["context"])]
                self.walk(node["body"], local, sub, guards + contexts, unit, path + "/body",
                          guard_sources + [self.source(unit, f"{path}/context/{i}")
                                           for i in range(len(contexts))])
            return
        if kind == "quantify" and node["quantifier"] == "forall":
            var = node["variable"]
            for value in self.contracts.domain(var["concept"]):
                local = {**env, var["name"]: value}
                sub = {**substitution, self.bindings[uid, path + "/variable"]["id"]: value}
                restriction = self.expr(node["restriction"], local, unit, path + "/restriction")
                self.walk(node["body"], local, sub, guards + [restriction], unit, path + "/body",
                          guard_sources + [self.source(unit, path + "/restriction")])
            return
        if kind == "op" and node["name"] == "when":
            condition = self.expr(node["args"]["condition"], env, unit, path + "/args/condition")
            self.walk(node["args"]["body"], env, substitution, guards + [condition],
                      unit, path + "/args/body",
                      guard_sources + [self.source(unit, path + "/args/condition")])
            return
        if kind == "op" and node["name"] == "norm":
            keyword = unit["provenance"]["normative_keyword"].replace("_", " ")
            if keyword not in {"MUST", "SHALL", "REQUIRED"}:
                raise DependencyError("modality", keyword, "this lowering supports positive duties only")
            identifier = "duty-" + sha([uid, path, substitution])[:20]
            decision = interpretation(self.contracts.profile, uid, path)
            constraint = boundary_constraint(self, unit, node, path, env, guards, guard_sources, decision)
            task = self.task(node["args"]["body"], env, unit, path + "/args/body", identifier,
                             "duty" if decision["kind"] == "trace" else "realization")
            self.duties.append({"id": identifier, "source": self.source(unit, path),
                               "kind": ("boundary_context" if constraint is not None else
                                        "duty" if actions(task) else "constraint_context"),
                               "satisfaction": decision, "constraint": constraint,
                               "modality": keyword, "substitution": substitution,
                               "activation": {"all": guards}, "activation_sources": guard_sources,
                               "task": task,
                               "discharge": ("not_applicable_to_boundary_constraint" if constraint is not None else
                                             "matching_operation_after_activation" if actions(task)
                                             else "not_applicable_to_constraint_context"),
                               "interruption": ("not_applicable" if constraint is not None else
                                                "retain_until_explicit_discharge")})
            return
        raise DependencyError("operator", node.get("name", kind), "unsupported requirement structure")


def check_substitution(packet, contracts, mapping):
    """Reject unbound handles and incompatible concrete object identities."""
    declarations = {b["id"]: b for b in packet["bindings"]}
    for binding, value in mapping.items():
        if binding not in declarations:
            raise ValueError("unknown source binding")
        if value not in contracts.domain(declarations[binding]["concept"]):
            raise ValueError("substitution violates source binding type")


def join_bindings(packet, contracts, left, right):
    declarations = {b["id"]: b for b in packet["bindings"]}
    if left not in declarations or right not in declarations:
        raise ValueError("correspondence needs binding references")
    a, b = declarations[left], declarations[right]
    ta, tb = contracts.concepts.get(a["concept"]), contracts.concepts.get(b["concept"])
    if ta is None or ta != tb:
        raise ValueError("correspondence has incompatible nominal types")
    return {"left": left, "right": right, "type": ta, "relation": "equal_runtime_identity",
            "domain": contracts.domain(a["concept"]),
            "status": "conditional_under_profile"}


def instantiate_join(packet, contracts, join, mapping):
    check_substitution(packet, contracts, mapping)
    if not {join["left"], join["right"]} <= mapping.keys():
        raise ValueError("join needs both scoped binding assignments")
    return mapping[join["left"]] == mapping[join["right"]]


def lower(packet, profile, graph, proposal=None):
    if profile.get("model_role", "normative") not in {"normative", "monitor"}:
        raise ValueError("model_role must be normative or monitor")
    contracts = Contracts(profile, packet, graph)
    compiler = Lowerer(packet, contracts)
    selected = profile["unit_ids"]
    available = {u["semantic_unit_id"]: u for u in packet["units"]}
    if not selected or len(selected) != len(set(selected)) or not set(selected) <= available.keys():
        raise ValueError("profile selects unknown or duplicate source units")
    coverage, blockers = [], []
    for uid in selected:
        checkpoint = deepcopy((compiler.rules, compiler.duties, compiler.gates, compiler.occurrences))
        try:
            compiler.walk(available[uid]["requirement"], {}, {}, [], available[uid])
            coverage.append({"unit_id": uid, "status": "lowered_under_profile"})
        except DependencyError as error:
            # An incomplete SU must not leave partially compiled rules behind.
            compiler.rules, compiler.duties, compiler.gates, compiler.occurrences = checkpoint
            blockers.append({"unit_id": uid, "kind": error.kind, "symbol": error.symbol,
                             "reason": str(error), "details": error.details,
                             "retrieval": contracts.retrieve(
                                 error.symbol, [available[uid]["provenance"]["source_block_id"]])})
            coverage.append({"unit_id": uid, "status": "blocked"})
    for duty in compiler.duties:
        check_substitution(packet, contracts, duty["substitution"])
    for operation in compiler.rules.values():
        operation["temporal_guards"] = [g for g in compiler.gates
                                       if g["operation"] == operation["id"]]
    composition = compose(packet, contracts, compiler)
    blockers.extend(composition["blockers"])
    # Conditional joins are explicit predicates, never global variable unification.
    bindings = [b for b in packet["bindings"] if b["unit_id"] in selected]
    joins = []
    for i, left in enumerate(bindings):
        for right in bindings[i + 1:]:
            if (left["unit_id"] != right["unit_id"]
                    and contracts.concepts.get(left["concept"]) is not None
                    and contracts.concepts.get(left["concept"]) == contracts.concepts.get(right["concept"])):
                joins.append(join_bindings(packet, contracts, left["id"], right["id"]))
    relation_feedback = []
    for link in (proposal or {}).get("links", []):
        relevant = [j for j in joins if {j["left"], j["right"]} <= set(link["participants"])]
        relation_feedback.append({"proposal_id": link["id"], "kind": link["kind"],
                                  "checked_joins": relevant,
                                  "status": "conditional_under_profile" if relevant else "not_discharged",
                                  "note": "Typed identity checks do not prove the proposed semantic relation."})
    ir = {
        "representation": "finite_executable_composition", "schema_version": 2,
        "source_s2_sha256": packet["source_s2_sha256"], "profile_sha256": sha(profile),
        "source_input": packet, "profile": profile,
        "transition_ready": not blockers, "readiness_scope": "selected_finite_profile",
        "blockers": blockers, "coverage": coverage,
        "out_of_scope": sorted(set(available) - set(selected)),
        "dependencies": list(contracts.dependencies.values()), "joins": joins,
        "relation_feedback": relation_feedback,
        **{key: value for key, value in composition.items() if key != "blockers"},
        "operations": list(compiler.rules.values()), "obligations": compiler.duties,
        "temporal_constraints": compiler.gates,
        "assumptions": profile["assumptions"],
        "environment": [{"id": e["id"], "guard": contracts.boolean(e["guard"], {}),
                         **contracts.effects(e, {}),
                         **({"semantic_event": e["semantic_event"]} if "semantic_event" in e else {})}
                        for e in profile["events"]],
        "proof_boundary": "Executable only under this explicit finite model; not an RFC correctness proof.",
    }
    ir["semantic_constraints"] = constraints(ir)
    ir["semantic_unresolved"] = [b for b in blockers if b["kind"] in {
        "requirement_semantics", "boundary_anchor", "boundary_event", "satisfaction_predicate"}]
    from composition_checks import check_lowering, check_connections
    ir["source_check"] = check_lowering(ir, contracts)
    ir["connectivity"] = check_connections(ir, proposal)
    for gap in ir["connectivity"]["gaps"]:
        if gap.get("required"):
            ir["blockers"].append(gap)
    if ir["source_check"]["errors"]:
        ir["blockers"].append({"kind": "source_preservation", "errors": ir["source_check"]["errors"]})
    ir["transition_ready"] = not ir["blockers"]
    return ir
