"""Deterministic, finite-scenario Maude lowering of the shared S3 vocabulary and B."""
from collections import Counter
from itertools import product
import json
import math

from src.s3.model_terms import Vocabulary, require


def app(name, *args):
    return f"{name}({', '.join(args)})" if args else name


def bag(terms):
    result = "nilB"
    for term in reversed(terms):
        result = app("bag", term, result)
    return result


def both(terms):
    parts = [t for t in terms if t != "true"]
    return "(" + " and ".join(parts) + ")" if parts else "true"


def either(terms):
    return "(" + " or ".join(terms) + ")" if terms else "false"


def neg(term):
    return f"(not {term})"


def combinations(lists):
    require(math.prod(map(len, lists)) <= 10000, "scenario", "finite grounding exceeds 10000 valuations")
    return product(*lists)


class Base:
    def __init__(self, model, scenario):
        self.vocab = Vocabulary(model["B"]["definitions"])
        self.sym = self.vocab.symbols
        self.names = {k: f"f{i}" for i, k in enumerate(self.sym)}
        self.sorts = {k: k for k in ("Bool", "Int", "String")}
        self.sorts.update(Fact="Fi", Message="Mi", Event="Ev")
        self.sorts.update({d["id"]: f"S{i}" for i, d in enumerate(self.sym.values()) if d["kind"] == "sort"})
        self.scenario = scenario
        self.atoms = {}
        self.lines = ["mod S3BASE is", "protecting INT .", "protecting STRING .",
                      "sorts Fi Mi Ev It Bag World .", "subsorts Fi Mi Ev < It < Bag .",
                      "op nilB : -> Bag [ctor] .", "op bag : Bag Bag -> Bag [ctor assoc comm id: nilB] .",
                      "op world : Bool Bag Bag Bag Bag -> World [ctor] .",
                      "op mult : It Bag -> Int .",
                      "eq mult(I:It,bag(I:It,R:Bag)) = 1 + mult(I:It,R:Bag) .",
                      "eq mult(I:It,R:Bag) = 0 [owise] .", "op valid : Bag -> Bool ."]
        self.domain = {}
        self.pools = {}
        self.rule_gaps = {}
        for key, mapping in (("domains", self.domain), ("fresh_pools", self.pools)):
            entries = scenario.get(key, {})
            require(isinstance(entries, dict), key, "expected a sort map")
            for sort, values in entries.items():
                require(sort in self.sorts and sort not in {"Fact","Message","Event"} and isinstance(values, list),
                        key, "expected a list of values of a declared data sort")
                if key == "fresh_pools":
                    require(all(isinstance(x, dict) and set(x) == {"atom"} for x in values),
                            key, "fresh pools require opaque identity atoms")
                rendered = [self.ground(x, sort) for x in values]
                require(len(rendered) == len(set(rendered)), key, "duplicate scenario value")
                mapping[sort] = rendered
        for name, sort in self.sorts.items():
            if name not in {"Bool","Int","String","Fact","Message","Event"}:
                self.lines.append(f"sort {sort} .")
        for key, symbol in self.sym.items():
            if symbol["kind"] in {"constructor", "fact", "message", "event"}:
                signature = " ".join(self.sorts[p["sort"]] for p in symbol["params"])
                self.lines.append(f"op {self.names[key]} : {signature} -> {self.sorts[symbol['result']]} [ctor] .")
        self.key_equations()
        self.rules = model["B"]["rules"]
        self.inputs = scenario.get("inputs", {})
        require(isinstance(self.inputs, dict), "scenario/inputs", "expected a map")
        expected = {r["id"] + "." + p["name"] for r in self.rules for p in r["P"] if p["source"] == "input"}
        require(self.inputs.keys() <= expected, "scenario/inputs", "unknown rule input")
        self.reserved = {v for values in self.pools.values() for v in values}
        self.initial = []
        initial_keys = set()
        require(isinstance(scenario.get("initial"), list), "scenario/initial", "expected an initial multiset")
        for term in scenario["initial"]:
            require(isinstance(term, list) and term and isinstance(term[0], str), "initial", "invalid fact/message")
            symbol = self.sym.get(term[0], {})
            require(symbol.get("kind") in {"fact","message"}, "initial", "expected fact or message")
            value = self.ground(term, symbol["result"], exclude_fresh=True)
            self.initial.append(value)
            if symbol["key"] is not None:
                args = dict(zip((p["name"] for p in symbol["params"]), term[1:]))
                key = (term[0], json.dumps([args[k] for k in symbol["key"]], sort_keys=True))
                require(key not in initial_keys, "initial", "duplicate initial fact key")
                initial_keys.add(key)
        unused = []
        for sort, values in self.pools.items():
            self.lines.append(f"op free{self.sorts[sort]} : {self.sorts[sort]} -> It [ctor] .")
            unused.extend(app("free"+self.sorts[sort], v) for v in values)
        for i, rule in enumerate(self.rules):
            try:
                if not rule["executable"]:
                    raise ValueError(str(rule.get("execution_gaps") or "incomplete rule"))
                lines = list(self.rule(i, rule))
                self.lines.extend(lines)
            except ValueError as exc:
                self.rule_gaps[rule["id"]] = str(exc)
        b = bag(self.initial)
        self.lines += ["op init : -> World .", f"eq init = world(false,{b},nilB,{b},{bag(unused)}) ."]

    def ground(self, x, sort, exclude_fresh=False):
        if isinstance(x, dict) and set(x) == {"atom"} and isinstance(x["atom"], str) and x["atom"]:
            require(sort not in {"Bool","Int","String","Fact","Message","Event"}, sort, "invalid identity sort")
            atom = self.atoms.setdefault((sort,x["atom"]), f"a{len(self.atoms)}")
            require(not exclude_fresh or atom not in self.reserved, sort, "reserved fresh identity supplied as input")
            return atom
        if isinstance(x, list) and x and isinstance(x[0], str):
            symbol = self.sym.get(x[0], {})
            require(symbol.get("kind") in {"constructor","fact","message"} and symbol["result"] == sort and
                    len(x)-1 == len(symbol["params"]), sort, f"ill-typed scenario constructor {x[0]}")
            return app(self.names[x[0]], *(self.ground(v,p["sort"],exclude_fresh) for p,v in zip(symbol["params"],x[1:])))
        require(type(x) in (bool,int,str) and {bool:"Bool",int:"Int",str:"String"}[type(x)] == sort,
                sort, "ill-typed scenario value")
        if isinstance(x, str):
            return '"s' + x.encode().hex() + '"'
        return str(x).lower()

    def key_equations(self):
        for name, d in self.sym.items():
            if d["key"] is None:
                continue
            params = d["params"]
            xs = {p["name"]: f"X{i}:{self.sorts[p['sort']]}" for i,p in enumerate(params)}
            ys = [xs[p["name"]] if p["name"] in d["key"] else f"Y{i}:{self.sorts[p['sort']]}" for i,p in enumerate(params)]
            first = app(self.names[name], *xs.values())
            second = app(self.names[name], *ys)
            self.lines.append(f"eq valid(bag({first},bag({second},R:Bag))) = false .")
            key_sorts = " ".join(xs[k].split(":")[1] for k in d["key"])
            keys = [xs[k] for k in d["key"]]
            prefix = self.names[name]
            find = app(prefix+"has", f"bag({first},R:Bag)", *keys)
            self.lines += [f"op {prefix}has : Bag {key_sorts} -> Bool .", f"eq {find} = true .",
                           f"eq {app(prefix+'has','R:Bag',*keys)} = false [owise] ."]
            for i,p in enumerate(params):
                if p["name"] not in d["key"]:
                    op = prefix+"get"+str(i)
                    self.lines += [f"op {op} : Bag {key_sorts} -> {self.sorts[p['sort']]} .",
                                   f"eq {app(op, f'bag({first},R:Bag)', *keys)} = {xs[p['name']]} ."]
        self.lines.append("eq valid(R:Bag) = true [owise] .")

    def term(self, term, env, state, events="nilB", post=None):
        """Return a Maude value and its domain-of-definition predicate."""
        term = self.vocab.normal(term)
        if not isinstance(term, list):
            if isinstance(term, str) and term.startswith("$"):
                require(term[1:] in env, term, "unbound variable")
                return env[term[1:]], "true"
            return self.ground(term, {bool:"Bool",int:"Int",str:"String"}[type(term)]), "true"
        name, args = term[0], term[1:]
        if name in {"pre","post"}:
            require(post is not None, name, "invalid observation boundary")
            return self.term(args[0], env, state if name == "pre" else post, events)
        child = [self.term(x,env,state,events,post) for x in (args[2:] if name == "get" else args)]
        vals = [x for x,_ in child]
        defs = [d for _,d in child]
        if name == "get":
            sym, role = args[:2]
            parameters = [p["name"] for p in self.sym[sym]["params"]]
            op = self.names[sym]
            return app(op+"get"+str(parameters.index(role)),state,*vals), both([*defs, app(op+"has",state,*vals)])
        if name in self.sym:
            require(self.sym[name]["kind"] in {"constructor","fact","message","event"}, name,
                    "external or unresolved operation requires an implementation")
            result = app(self.names[name],*vals)
        elif name in {"has","count","on"}:
            result = app("mult",vals[0],events if name == "on" else state)
            if name != "count":
                result = f"({result} > 0)"
        elif name in {"eq","lt","le","gt","ge","add","sub"}:
            op = {"eq":"==","lt":"<","le":"<=","gt":">","ge":">=","add":"+","sub":"-"}[name]
            result = f"({vals[0]} {op} {vals[1]})"
        elif name in {"min","max","not","and","or"}:
            result = ({"not":lambda:neg(vals[0]), "and":lambda:both(vals), "or":lambda:either(vals)}[name]()
                      if name in {"not","and","or"} else app(name,*vals))
        elif name == "if":
            result = f"(if {vals[0]} then {vals[1]} else {vals[2]} fi)"
            return result, both([defs[0],f"(if {vals[0]} then {defs[1]} else {defs[2]} fi)"])
        else:
            raise ValueError(f"unsupported model operation {name}")
        return result, both(defs)

    def rule(self, i, r):
        env, choice, fresh = {}, {}, []
        for j,p in enumerate(r["P"]):
            name,sort = p["name"],p["sort"]
            if p["source"] == "match":
                env[name] = f"V{j}:{self.sorts[sort]}"
            elif p["source"] == "fresh":
                require(sort in self.pools, r["id"], f"missing fresh pool for {sort}")
                env[name] = f"V{j}:{self.sorts[sort]}"
                fresh.append(app("free"+self.sorts[sort],env[name]))
            else:
                key = r["id"]+"."+name
                if key in self.inputs:
                    require(isinstance(self.inputs[key], list), key, "expected finite input choices")
                    choice[name] = [self.ground(x,sort,True) for x in self.inputs[key]]
                else:
                    require(sort in self.domain, key, "missing finite input domain")
                    # Validate nested identity occurrences as well as top-level values.
                    choice[name] = [self.ground(x,sort,True) for x in self.scenario["domains"][sort]]
        for j, values in enumerate(combinations(list(choice.values()))):
            binding = env | dict(zip(choice,values))
            match = [self.term(t,binding,"nilB")[0] for t in r["M"]]
            pre = bag([*match,"R:Bag"])
            keep = Counter(match)
            for t in r["E"]["consume"]:
                value = self.term(t,binding,pre)[0]
                keep[value] -= 1
                require(keep[value] >= 0,r["id"],"resource consumed more than matched")
            outputs = [self.term(t,binding,pre) for t in r["E"]["produce"]]
            post = bag([*keep.elements(),*(v for v,d in outputs),"R:Bag"])
            events = [self.term(t,binding,pre,post=post) for t in r["L"]]
            guard, defined = self.term(r["G"],binding,pre)
            cond = both([defined,guard,*(d for _,d in outputs),*(d for _,d in events),app("valid",post)])
            left = app("world","B:Bool","Prev:Bag","Evts:Bag",pre,bag([*fresh,"F:Bag"]))
            right = app("world","true",pre,bag([v for v,d in events]),post,"F:Bag")
            yield f"crl [r{i}v{j}] : {left} => {right} if {cond} = true ."

    def module(self):
        head, *body = self.lines
        decls = [f"op {v} : -> {self.sorts[s]} [ctor] ." for (s,_),v in self.atoms.items()]
        # Sort declarations precede their use by opaque atoms.
        return "\n".join([head,*body,*decls,"endm",""])
