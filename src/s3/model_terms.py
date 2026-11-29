"""Sort checking for the prefix terms shared by definitions, rules and observations."""

from collections import Counter
import json
import re

from .model_format import SORTS


def require(condition, where, message):
    if not condition:
        raise ValueError(f"{where}: {message}")


def unique(rows, field, where):
    result = {}
    for row in rows:
        key = row[field]
        require(key not in result, where, f"duplicate {field} {key!r}")
        result[key] = row
    return result


_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]*\Z")
_INT = {"lt", "le", "gt", "ge", "add", "sub", "min", "max"}
_BUILTINS = _INT | {"eq", "and", "or", "not", "if", "has", "count", "get", "on", "pre", "post"}


def application(term, where):
    require(isinstance(term, list) and term and isinstance(term[0], str), where,
            "expected a prefix application [operator, ...]")
    return term[0], term[1:]


class Vocabulary:
    def __init__(self, definitions):
        self.symbols = unique(definitions, "id", "definitions")
        self.sorts = SORTS | {d["id"] for d in definitions if d["kind"] == "sort"}
        self.dependencies = {}
        self.missing = {}
        for name, d in self.symbols.items():
            require(_IDENT.fullmatch(name) and name not in SORTS | _BUILTINS, name,
                    "invalid or reserved definition id")
            params = unique(d["params"], "name", name)
            for role, p in params.items():
                require(_IDENT.fullmatch(role) and p["sort"] in self.sorts, name,
                        f"invalid role or unknown sort in {p}")
            kind, result, key = d["kind"], d["result"], d["key"]
            fixed = {"sort": name, "fact": "Fact", "message": "Message", "event": "Event"}
            require(result in self.sorts and result == fixed.get(kind, result), name,
                    f"invalid result sort {result} for {kind}")
            require(kind != "sort" or not params, name, "a sort has no parameters")
            require(kind in fixed or result not in {"Fact", "Message", "Event"}, name,
                    "configuration items and event labels need their declared kind")
            require(key is None or (kind == "fact" and len(set(key)) == len(key)
                                    and set(key) <= params.keys()), name, "invalid fact key")
            require(kind == "function" or d["equation"] is None, name, "unexpected equation")
            deps = {p["sort"] for p in params.values()} | {result}
            self.dependencies[name] = (deps - SORTS) - {name}
        for name, d in self.symbols.items():
            if d["kind"] == "function":
                if d["equation"] is None:
                    self.missing[name] = ["missing defining equation"]
                else:
                    env = {p["name"]: p["sort"] for p in d["params"]}
                    self.expect(d["equation"], d["result"], env, name, self.dependencies[name])
        # Cyclic equations need a termination interpretation beyond this executable profile.
        for name, d in self.symbols.items():
            if d["kind"] == "function" and name in closure(self.dependencies[name], self.dependencies):
                self.missing.setdefault(name, []).append("recursive equation needs a termination interpretation")

    def expect(self, term, expected, env, where, used, *, event=False, emission=False):
        actual = self.infer(term, env, where, used, event=event, emission=emission)
        require(actual == expected, where, f"expected {expected}, got {actual} for {term!r}")

    def normal(self, term, substitutions=None, active=()):
        """Expand typed nonrecursive equations. Free constructors retain their identity."""
        if not isinstance(term, list):
            if isinstance(term, str) and term.startswith("$"):
                return (substitutions or {}).get(term[1:], term)
            return term
        name, args = term[0], [self.normal(x, substitutions, active) for x in term[1:]]
        symbol = self.symbols.get(name, {})
        if symbol.get("equation") is not None and name not in active:
            env = dict(zip((p["name"] for p in symbol["params"]), args))
            return self.normal(symbol["equation"], env, (*active, name))
        return [name, *args]

    def infer(self, term, env, where, used, *, event=False, emission=False):
        if type(term) is bool:
            return "Bool"
        if type(term) is int:
            return "Int"
        if isinstance(term, str):
            if term.startswith("$"):
                require(term[1:] in env, where, f"unbound variable {term}")
                return env[term[1:]]
            return "String"
        op, args = application(term, where)
        if op in {"pre", "post"}:
            require(emission and len(args) == 1, where, f"{op} belongs inside an emitted event argument")
            return self.infer(args[0], env, where, used)
        if op == "get":
            require(len(args) >= 2 and all(isinstance(x, str) for x in args[:2]), where,
                    "get takes fact id, role and key arguments")
            fact = self.symbols.get(args[0])
            require(fact and fact["kind"] == "fact" and fact["key"] is not None, where,
                    f"get requires a keyed fact: {args[0]}")
            roles = {p["name"]: p["sort"] for p in fact["params"]}
            require(args[1] in roles and args[1] not in fact["key"], where, "unknown or key-valued field")
            used.add(fact["id"])
            signature = [roles[k] for k in fact["key"]]
            arguments, result = args[2:], roles[args[1]]
        elif op in self.symbols:
            sym = self.symbols[op]
            require(sym["kind"] != "sort", where, f"{op} is a sort, not a term")
            used.add(op)
            arguments, result = args, sym["result"]
            signature = [p["sort"] for p in sym["params"]]
        else:
            types = [self.infer(a, env, where, used, event=event, emission=emission) for a in args]
            if op in _INT and types == ["Int", "Int"]:
                return "Bool" if op in {"lt", "le", "gt", "ge"} else "Int"
            if op == "eq" and len(types) == 2 and types[0] == types[1]:
                return "Bool"
            if op == "not" and types == ["Bool"]:
                return "Bool"
            if op in {"and", "or"} and types and set(types) == {"Bool"}:
                return "Bool"
            if op == "if" and len(types) == 3 and types[0] == "Bool" and types[1] == types[2]:
                return types[1]
            if op in {"has", "count"} and types in (["Fact"], ["Message"]):
                return "Bool" if op == "has" else "Int"
            if op == "on" and event and types == ["Event"]:
                return "Bool"
            raise ValueError(f"{where}: unknown or ill-typed application {op}{types}")
        require(len(arguments) == len(signature), where, f"{op} expects {len(signature)} arguments")
        for arg, sort in zip(arguments, signature):
            self.expect(arg, sort, env, where, used, event=event, emission=emission)
        return result


def closure(seeds, edges):
    found, pending = set(), list(seeds)
    while pending:
        item = pending.pop()
        if item not in found:
            found.add(item)
            pending.extend(edges.get(item, ()))
    return found


def pattern_vars(term, vocab, where):
    if not isinstance(term, list):
        return {term[1:]} if isinstance(term, str) and term.startswith("$") else set()
    op, args = application(term, where)
    symbol = vocab.symbols.get(op)
    require(symbol and symbol["kind"] == "constructor", where, "local patterns contain only data constructors")
    return set().union(*(pattern_vars(arg, vocab, where) for arg in args))


def check_rule(r, vocab):
    """Return direct dependencies, potential writes/emissions and incomplete components."""
    name = r["id"]
    p = unique(r["P"], "name", name)
    env = {key: v["sort"] for key, v in p.items()}
    for var, sort in env.items():
        require(_IDENT.fullmatch(var) and sort in vocab.sorts, name, f"invalid parameter {var}:{sort}")
        if p[var]["source"] == "fresh":
            require(sort not in SORTS, name, "fresh allocation needs an identity sort")
    used, writes, bound = set(env.values()) - SORTS, set(), set()
    missing = [f"{key} is unknown" for key in ("M", "G", "L", "E") if r[key] is None]

    def item(term):
        op, args = application(term, name)
        require(op in vocab.symbols and vocab.symbols[op]["kind"] in {"fact", "message"},
                name, "expected a fact or a message")
        vocab.infer(term, env, name, used)
        return op, args

    for term in r["M"] or []:
        _, args = item(term)
        for arg in args:
            bound.update(pattern_vars(arg, vocab, name))
    if r["M"] is not None:
        for var, parameter in p.items():
            if parameter["source"] == "match":
                require(var in bound, name, f"match does not bind ${var}")
            if parameter["source"] == "fresh":
                require(var not in bound, name, f"fresh identity ${var} already occurs in match")
    if r["G"] is not None:
        vocab.expect(r["G"], "Bool", env, name, used)
    for term in r["L"] or []:
        op, _ = application(term, name)
        require(op in vocab.symbols and vocab.symbols[op]["kind"] == "event", name, "expected an event application")
        vocab.expect(term, "Event", env, name, used, emission=True)
        writes.add(op)
    if r["E"] is not None:
        produced_keys = set()
        for action, terms in r["E"].items():
            for term in terms:
                op, args = item(term)
                writes.add(op)
                symbol = vocab.symbols[op]
                if action == "produce" and symbol["key"] is not None:
                    args_by_role = dict(zip((p["name"] for p in symbol["params"]), args))
                    key = (op, json.dumps([args_by_role[k] for k in symbol["key"]]))
                    require(key not in produced_keys, name, f"two writes to the same {op} key")
                    produced_keys.add(key)
        if r["M"] is not None:
            consumed = Counter(map(json.dumps, r["E"]["consume"]))
            matched = Counter(map(json.dumps, r["M"]))
            require(not (consumed - matched), name, "consumption exceeds the local match")
    return used, writes, missing
