"""Interpret the path component of one saved C3 requirement on supplied observations.

This is a compositional reference evaluator. Reachability, scheduling and completeness
of a supplied execution are the caller's responsibility. None of its observations
enable, consume or modify a protocol step.
"""
from .requirements import background_mode
def conjunction(values):
    values = list(values)
    return False if False in values else None if None in values else True


def disjunction(values):
    values = list(values)
    return True if True in values else None if None in values else False


def inverse(value):
    return None if value is None else not value


def interpret_path(q, sources, length, *, observe, referent, domain, complete=False):
    """observe(beta, i, env) reads beta.at on step i, with original variable names.
    referent(declaration,i,env) resolves a scope name in this context. Only an explicit
    S2 quantifier enumerates domain(declaration,i,env). None means unknown.
    """
    unit = sources.units[q["unit"]]
    paths = unit["locations"]
    at = {v:k for k,v in paths.items()}
    strength = {b["norm_pointer"]: b["anchor"]["keyword"] for b in unit["norm_bindings"]}
    obs = {b["id"]:b for b in q["beta"]}
    criteria = {c["node"]:c for c in q["phi"]}
    gaps, instances = set(), []
    soft = {"SHOULD","SHOULD_NOT","RECOMMENDED","NOT_RECOMMENDED"}
    permission = {"MAY","OPTIONAL"}
    negative = {"MUST_NOT","SHALL_NOT","SHOULD_NOT","NOT_RECOMMENDED"}

    def missing(message):
        gaps.add(message)
        return None

    def future(values, mode):
        result = mode(values)
        if not complete and ((result is True and mode is conjunction) or
                             (result is False and mode is disjunction)):
            return None
        return result

    def formula(t, key, i, env, body, anchor):
        if not isinstance(t,list):
            return t
        op, args = t[0], t[1:]
        def sub(x,j=i):
            return formula(x,key,j,env,body,anchor)
        def obligation(result, observed):
            if anchor and strength[paths[anchor]] not in permission:
                instances.append({"norm":anchor,"criterion":key,"entry":i,"objects":dict(env),
                                  "fulfilled":result,"fulfilled_at":next((j for j,v in observed if v is True),None)})
            return result
        if op == "body":
            return body(i)
        if op == "obs":
            b = obs[args[0]]
            value = observe(b,i,dict(env))
            if value is None:
                return missing(f"{b['node']}: undefined {b['at']} observation at step {i}")
            return value
        if op == "child":
            return visit(args[0],i,env,anchor)
        if op in {"eventually","always"}:
            observations = [(j,sub(args[0],j)) for j in range(i,length)]
            result = future((v for _,v in observations),
                            disjunction if op=="eventually" else conjunction)
            return obligation(result,observations) if op == "eventually" else result
        if op == "within":
            start = sub(args[1])
            if start is None:
                return None
            deadline = start + args[0]
            pending, last = [], start
            for j in range(i,length):
                clock = sub(args[1],j)
                if type(clock) is not int or clock < last:
                    return missing(f"{key}: undefined or decreasing deadline clock")
                if clock > deadline:
                    return obligation(disjunction(v for _,v in pending),pending)
                pending.append((j,sub(args[2],j)))
                last = clock
            return obligation(future((v for _,v in pending),disjunction),pending)
        if op == "until":
            preceding, ends = [], []
            for j in range(i,length):
                ends.append(conjunction([*preceding,sub(args[1],j)]))
                preceding.append(sub(args[0],j))
            if not complete and conjunction(preceding) is not False:
                ends.append(None)
            return disjunction(ends)
        if op in {"all_paths","exists_path"}:
            return missing(f"{key}: branching quantification requires alternative executions")
        values = [sub(x) for x in args]
        if op == "and":
            return conjunction(values)
        if op == "or":
            return disjunction(values)
        if op == "not":
            return inverse(values[0])
        if None in values:
            return None
        left,right = values
        return {"eq":lambda:left==right, "lt":lambda:left<right, "le":lambda:left<=right,
                "gt":lambda:left>right, "ge":lambda:left>=right}[op]()

    judgements = []
    def visit(key,i,env,anchor=None):
        data = sources.nodes[key]["data"]
        path = paths[key]
        kind = data["kind"]
        def child(suffix,j=i,local=env,current=anchor):
            return visit(at[path+suffix],j,local,current)
        def body(j):
            if kind == "scope":
                local = dict(env)
                for name in data["bindings"]:
                    decl = sources.nodes[key]["env"][name]
                    value = referent(decl,j,dict(local))
                    if value is None:
                        return missing(f"{decl}: unresolved local referent")
                    local[name] = value
                restrictions = []
                for n in range(len(data["context"])):
                    suffix = f"/context/{n}"
                    ctx = at[path+suffix]
                    mode = background_mode(criteria.get(ctx),obs)
                    value = child(suffix,j,local)
                    if mode == "applicability":
                        restrictions.append(value)
                    elif mode != "definition" or value is not True:
                        return missing(f"{ctx}: unresolved or inconsistent defining context")
                applicable = conjunction(restrictions)
                if applicable is not True:
                    return inverse(applicable)
                return child("/body",j,local)
            if kind == "quantify":
                name = data["variable"]["name"]
                decl = sources.nodes[key]["env"][name]
                items = domain(decl,j,dict(env))
                if items is None:
                    return missing(f"{key}: unknown quantifier domain at entry")
                values = []
                for item in items:
                    local = env | {name:item}
                    eligible = child("/restriction",j,local) if data["restriction"] is not None else True
                    if eligible is not False:
                        value = child("/body",j,local) if eligible is True else None
                        values.append(value)
                return (conjunction if data["quantifier"]=="forall" else disjunction)(values)
            if kind != "op":
                return missing(f"{key}: unresolved atomic criterion")
            op = data["name"]
            if op == "when":
                condition = child("/args/condition",j)
                return child("/args/body",j) if condition is True else inverse(condition)
            if op == "requires":
                return disjunction([inverse(child("/args/body",j)),child("/args/condition",j)])
            if op == "norm":
                force = strength[path]
                content = child("/args/body",j,current=key)
                result = inverse(content) if force in negative else content
                judgements.append({"norm":key,"strength":force,"entry":j,"objects":dict(env),
                                   "content":result,"permission":force in permission})
                return True if force in soft | permission else result
            if op in {"all","any"}:
                # Inside a norm this is ordinary logic over a single bound occurrence.
                # Combining distinct modalities in a disjunction needs a deontic policy.
                if op=="any" and anchor is None and any(p.startswith(path+"/") for p in strength):
                    return missing(f"{key}: disjunction of normative forces needs an interpretation")
                return (conjunction if op=="all" else disjunction)(
                    child(f"/args/items/{k}",j) for k in range(len(data["args"]["items"])))
            if op == "not":
                if anchor is None and any(p.startswith(path+"/") for p in strength):
                    return missing(f"{key}: negated normative force needs an interpretation")
                return inverse(child("/args/body",j))
            if op in {"only_after","before"}:
                first,second = (("event","body") if op=="only_after" else ("first","second"))
                past = [child("/args/"+first,k) for k in range(j)]
                tests = []
                for k in range(j,length):
                    tests.append(disjunction([inverse(child("/args/"+second,k)),disjunction(past)]))
                    past.append(child("/args/"+first,k))
                return future(tests,conjunction)
            return missing(f"{key}: occurrence/window interpretation needed for {op}")
        criterion = criteria.get(key)
        if criterion is None:
            return body(i)
        if criterion["test"] is None:
            return missing(f"{key}: unresolved criterion")
        return formula(criterion["test"],key,i,env,body,anchor)

    if q["over"] not in {"complete_paths","steps"} or length < 1:
        verdict = missing("requires a nonempty path or step interpretation")
    elif q["over"] == "steps":
        verdict = future((visit(q["T"],i,{}) for i in range(length)),conjunction)
    else:
        verdict = visit(q["T"],0,{})
    return {"mandatory_on_path":verdict,"judgements":judgements,"instances":instances,
            "gaps":sorted(gaps),"complete":complete}
