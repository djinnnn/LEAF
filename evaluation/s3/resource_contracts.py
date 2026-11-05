"""Typed finite interface contracts; independent of RFC-specific lowering.

Effects read the pre-state and commit simultaneously. Evidence checking here
checks references and pins, not natural-language entailment.
"""
from collections import deque
from itertools import product

from executable_contracts import sha


class ContractModel:
    def __init__(self, profile, evidence):
        if profile.get("representation") != "finite_resource_contracts":
            raise ValueError("not a resource contract profile")
        self.profile = profile
        self.objects = profile["objects"]
        self.types = profile["types"]
        self.parameters = profile["parameters"]
        self.ids = sorted(self.objects)
        self.fields = {t: sorted(fs) for t, fs in self.types.items()}
        self.positions = {name: i for i, name in enumerate(self.ids)}
        self.domains = {t: [n for n in self.ids if self.objects[n]["type"] == t]
                        for t in self.types}
        if not self.ids or any(not values for values in self.domains.values()):
            raise ValueError("object domains must be nonempty")
        sources = {s["id"]: s for s in evidence["sources"]}
        if len(sources) != len(evidence["sources"]):
            raise ValueError("duplicate evidence IDs")
        for ref, pin in profile["evidence_pins"].items():
            if ref not in sources or any(sources[ref].get(k) != v for k, v in pin.items()):
                raise ValueError("source evidence pin mismatch: " + ref)
        for name, spec in profile["parameter_types"].items():
            self.check_value(self.parameters[name], spec)
        if self.parameters.keys() != profile["parameter_types"].keys():
            raise ValueError("parameter declarations differ")
        for name, obj in self.objects.items():
            if obj["type"] not in self.types:
                raise ValueError("unknown object type")
            specs = self.types[obj["type"]]
            if obj["fields"].keys() != specs.keys():
                raise ValueError("object fields differ from declaration")
            for field, spec in specs.items():
                self.check_value(obj["fields"][field], spec)
        self.bindings = {}
        names = set()
        for rule in profile["rules"]:
            if rule["id"] in names:
                raise ValueError("duplicate rule ID")
            names.add(rule["id"])
            if (not rule["evidence_refs"] and not rule["assumption_ids"]):
                raise ValueError("rule needs evidence or explicit assumption")
            if not set(rule["evidence_refs"]) <= profile["evidence_pins"].keys():
                raise ValueError("rule evidence is not pinned")
            if not set(rule["assumption_ids"]) <= profile["assumptions"].keys():
                raise ValueError("unknown rule assumption")
            env = rule["bind"]
            if any(t not in self.types for t in env.values()):
                raise ValueError("unknown binding type")
            self.require_type(rule["guard"], env, "bool")
            writes = []
            for effect in rule["set"]:
                var, field = effect["target"]
                spec = self.types[env[var]][field]
                if spec.get("static", False):
                    raise ValueError("cannot update a static field")
                self.require_type(effect["value"], env, self.sort(spec))
                writes.append((var, field))
            if len(writes) != len(set(writes)):
                raise ValueError("duplicate simultaneous write")
            if not writes and not rule.get("stutter", False):
                raise ValueError("empty effects need explicit stutter semantics")
            self.bindings[rule["id"]] = [
                dict(zip(env, values))
                for values in product(*(self.domains[t] for t in env.values()))]
        for inv in profile["invariants"]:
            self.require_type(inv["expression"], {}, "bool")
        for metric in profile["metrics"].values():
            self.require_type(metric, {}, "int")
        for target in profile["targets"].values():
            self.require_type(target, {}, "bool")
        for duty in profile["cleanup_obligations"]:
            self.require_type(duty["trigger"], {}, "bool")
            self.require_type(duty["fulfilled"], {}, "bool")
        self.initial = self.pack({n: dict(o["fields"]) for n, o in self.objects.items()})

    @staticmethod
    def sort(spec):
        return "ref:" + spec["target"] if spec["kind"] == "ref" else (
            "str" if spec["kind"] == "enum" else spec["kind"])

    def check_value(self, value, spec):
        kind = spec["kind"]
        valid = {
            "bool": lambda: type(value) is bool,
            "int": lambda: type(value) is int and spec.get("min", value) <= value <= spec.get("max", value),
            "enum": lambda: isinstance(value, str) and value in spec["values"],
            "ref": lambda: isinstance(value, str) and value in self.objects
                           and self.objects[value]["type"] == spec["target"],
        }
        if kind not in valid or not valid[kind]():
            raise ValueError("value violates declared type/domain")

    def expr_type(self, expr, env):
        if type(expr) in (bool, int, str):
            return {bool: "bool", int: "int", str: "str"}[type(expr)]
        if not isinstance(expr, dict) or len(expr) != 1:
            raise ValueError("expression must have one operator")
        op, args = next(iter(expr.items()))
        if op == "field":
            var, field = args
            return self.sort(self.types[env[var]][field])
        if op == "id":
            return "ref:" + env[args]
        if op == "object":
            return "ref:" + self.objects[args]["type"]
        if op == "param":
            return self.sort(self.profile["parameter_types"][args])
        if op in {"all", "any"}:
            for x in args:
                self.require_type(x, env, "bool")
            return "bool"
        if op == "not":
            self.require_type(args, env, "bool")
            return "bool"
        if op in {"eq", "ne", "lt", "le", "gt", "ge", "add", "sub"}:
            if not isinstance(args, list) or len(args) != 2:
                raise ValueError("binary expression needs two operands")
            left, right = (self.expr_type(x, env) for x in args)
            if left != right or (op not in {"eq", "ne"} and left != "int"):
                raise ValueError("incompatible expression operands")
            return "int" if op in {"add", "sub"} else "bool"
        if op in {"count", "sum"}:
            if args["bind"] in env or args["type"] not in self.types:
                raise ValueError("aggregate binding shadows a variable or has unknown type")
            local = {**env, args["bind"]: args["type"]}
            self.require_type(args["where"], local, "bool")
            if op == "sum":
                self.require_type(args["value"], local, "int")
            return "int"
        raise ValueError("unknown expression operator: " + op)

    def require_type(self, expr, env, expected):
        if self.expr_type(expr, env) != expected:
            raise ValueError("expression type mismatch")

    def evaluate(self, expr, env, state):
        if not isinstance(expr, dict):
            return expr
        op, args = next(iter(expr.items()))
        ev = lambda x: self.evaluate(x, env, state)
        if op == "field":
            return state[env[args[0]]][args[1]]
        if op == "id":
            return env[args]
        if op == "object":
            return args
        if op == "param":
            return self.parameters[args]
        if op == "all":
            return all(ev(x) for x in args)
        if op == "any":
            return any(ev(x) for x in args)
        if op == "not":
            return not ev(args)
        if op in {"count", "sum"}:
            values = []
            for name in self.domains[args["type"]]:
                local = {**env, args["bind"]: name}
                if self.evaluate(args["where"], local, state):
                    values.append(1 if op == "count" else self.evaluate(args["value"], local, state))
            return sum(values)
        a, b = (ev(x) for x in args)
        return {"eq": lambda: a == b, "ne": lambda: a != b,
                "lt": lambda: a < b, "le": lambda: a <= b,
                "gt": lambda: a > b, "ge": lambda: a >= b,
                "add": lambda: a + b, "sub": lambda: a - b}[op]()

    def pack(self, state):
        return tuple(tuple(state[n][f] for f in self.fields[self.objects[n]["type"]])
                     for n in self.ids)

    def unpack(self, packed):
        return {n: dict(zip(self.fields[self.objects[n]["type"]], values))
                for n, values in zip(self.ids, packed)}

    def successors(self, packed):
        state = self.unpack(packed)
        for rule in self.profile["rules"]:
            for env in self.bindings[rule["id"]]:
                if not self.evaluate(rule["guard"], env, state):
                    continue
                writes = {}
                for effect in rule["set"]:
                    var, field = effect["target"]
                    name = env[var]
                    key = (name, field)
                    if key in writes:
                        raise ValueError("aliased simultaneous write")
                    value = self.evaluate(effect["value"], env, state)
                    self.check_value(value, self.types[self.objects[name]["type"]][field])
                    writes[key] = value
                target = {n: dict(fields) for n, fields in state.items()}
                for (name, field), value in writes.items():
                    target[name][field] = value
                yield {
                    "kind": rule["actor"], "id": rule["id"], "substitution": env,
                    "sources": [{"evidence_id": e, **self.profile["evidence_pins"][e]}
                                for e in rule["evidence_refs"]],
                    "assumption_ids": rule["assumption_ids"],
                    "effects": [{"object": n, "field": f, "before": state[n][f], "after": v}
                                for (n, f), v in writes.items()],
                }, self.pack(target)

    def serialize(self, packed):
        state = self.unpack(packed)
        ev = lambda x: self.evaluate(x, {}, state)
        return {
            "objects": state,
            "violations": [i["id"] for i in self.profile["invariants"] if not ev(i["expression"])],
            "metrics": {k: ev(v) for k, v in self.profile["metrics"].items()},
            "targets": {k: ev(v) for k, v in self.profile["targets"].items()},
            "obligations": [{"id": d["id"], "status": (
                "inactive" if not ev(d["trigger"]) else
                "fulfilled" if ev(d["fulfilled"]) else "pending")}
                for d in self.profile["cleanup_obligations"]],
        }


def explore_contracts(profile, evidence, max_states=20000):
    if type(max_states) is not int or max_states < 1:
        raise ValueError("max_states must be positive")
    model = ContractModel(profile, evidence)
    states, indices, edges = [model.initial], {model.initial: 0}, []
    parents, queue, complete = {0: None}, deque([model.initial]), True
    while queue:
        state = queue.popleft()
        for label, target in model.successors(state):
            if target not in indices:
                if len(states) >= max_states:
                    complete = False
                    continue
                indices[target] = len(states)
                states.append(target)
                queue.append(target)
                parents[indices[target]] = len(edges)
            edges.append({"from": indices[state], "to": indices[target], **label})
    serialized = [model.serialize(s) for s in states]
    graph = {
        "executable_ir_sha256": sha(profile), "initial": 0, "complete": complete,
        "states": serialized, "edges": edges, "max_states": max_states,
        "activated_obligations": [d["id"] for d in profile["cleanup_obligations"]
                                  if any(next(x for x in s["obligations"] if x["id"] == d["id"])
                                         ["status"] != "inactive" for s in serialized)],
        "boundary": profile["boundary"],
    }
    def witness(index):
        path = []
        while parents[index] is not None:
            edge = edges[parents[index]]
            path.append(edge)
            index = edge["from"]
        return list(reversed(path))
    target_results = {}
    for name in profile["targets"]:
        found = next((i for i, s in enumerate(serialized) if s["targets"][name]), None)
        target_results[name] = {
            "status": "reachable" if found is not None else "unreachable" if complete else "unknown",
            "state": found, "trace": witness(found) if found is not None else [],
        }
    return graph, {
        "status": "complete" if complete else "incomplete",
        "safety": "counterexample" if any(s["violations"] for s in serialized)
                  else "pass" if complete else "unknown",
        "states": len(states), "transitions": len(edges),
        "maxima": {k: max(s["metrics"][k] for s in serialized) for k in profile["metrics"]},
        "maxima_scope": "exact within profile" if complete else "observed lower bounds only",
        "targets": target_results, "boundary": profile["boundary"],
    }


def s4_adapter(profile, graph):
    """Reuse the explicit finite backend without claiming source S2 coverage."""
    if not graph["complete"] or graph["executable_ir_sha256"] != sha(profile):
        raise ValueError("S4 requires the complete matching contract graph")
    ir = {
        "transition_ready": True, "readiness_scope": "authored_finite_external_contracts",
        "profile": profile, "temporal_constraints": profile["invariants"],
        "obligations": [{"id": d["id"], "source": d["source"]}
                        for d in profile["cleanup_obligations"]],
    }
    return ir, {**graph, "executable_ir_sha256": sha(ir)}
