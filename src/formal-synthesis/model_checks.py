"""Lower local S3 predicates in their original S2 scope and run actual Maude searches."""
import json
import re
import subprocess

from model_maude import Base, app, both, combinations, either, neg
from src.s3.model import assemble_model, assess_readiness
from src.s3.model_format import VERSION
from src.s3.model_sources import Sources
from src.s3.requirements import background_mode
from src.s3.model_terms import require
from src.s3.runtime import index_structure, validate_shape
from src.s3.s2_input import BCP14Keyword, _norms


def checked_model(saved):
    model = saved.get("model", saved)
    require(model.get("schema_version") == VERSION, "S4", "expected a saved s3-model/v1")
    units = list(model["sources"].items())
    units.sort(key=lambda pair: int(pair[0][1:]))
    intake = {"semantic_units": [], "norm_bindings": [], "section_status": []}
    for i,(uid, source) in enumerate(units):
        require(uid == f"u{i}", "sources", "noncanonical unit id")
        expected = {path:n["anchor_id"] for path,n in _norms(source["unit"]["requirement"],"/requirement")}
        actual = {}
        for b in source["norm_bindings"]:
            BCP14Keyword(b["anchor"]["keyword"])
            require(b["norm_pointer"] not in actual and b["unit_pointer"] == source["unit_pointer"],uid,
                    "duplicate or foreign normative anchor")
            actual[b["norm_pointer"]] = b["anchor"]["id"]
        require(actual == expected,uid,"norm anchors differ from the original tree")
        intake["semantic_units"].append({k:source[k] for k in ("section_id","unit_pointer","unit")})
        intake["norm_bindings"].extend(source["norm_bindings"])
    sources = Sources(index_structure(intake))
    require(sources.units == model["sources"], "sources", "saved handles differ from source indexing")
    rules = [{k:r[k] for k in ("id","P","M","G","L","E","basis")} for r in model["B"]["rules"]]
    reqs = [{k:q[k] for k in ("unit","beta","phi","over")} for q in model["C"]]
    defs = model["B"]["definitions"]
    validate_shape("C1", {"definitions":defs,"bindings":model["bindings"],"notes":[]})
    validate_shape("C2", {"rules":rules,"notes":[]})
    validate_shape("C3", {"requirements":reqs,"notes":[]})
    # Revalidate structural and typing claims at the interchange boundary. Preserve
    # producer gaps/assumptions and retain gaps discovered by the current reader.
    notes = [{"kind":kind,"target":key,"value":v} for kind,field in
             (("assumption","assumptions"),("verification_input","verification_inputs"),("closed_event","closed_events"))
             for key,values in model.get(field,{}).items() for v in values]
    for r in model["B"]["rules"]:
        require(type(r.get("executable")) is bool,r["id"],"expected an explicit executable status")
        if not r.get("executable"):
            notes.append({"target":r["id"],"kind":"gap","value":"producer marks rule incomplete"})
    fresh = assemble_model(model["document_id"],sources,defs,model["bindings"],rules,reqs,notes)
    for q in model["C"]:
        require(sources.roots[q["unit"]] == q["T"], q["unit"], "incorrect S2 root")
    known = sources.units.keys() | sources.nodes.keys() | sources.vocab.symbols.keys() | {r["id"] for r in rules}
    for field in ("gaps","dependencies"):
        for k,values in model.get(field,{}).items():
            require(k in known and isinstance(values,list) and all(isinstance(v,str) for v in values), k,
                    "invalid dependency/gap")
            require(field != "dependencies" or set(values) <= known, k, "unknown dependency in saved model")
            fresh[field][k] = sorted(set(fresh[field].get(k,[])) | set(values))
    readiness = assess_readiness(fresh,intake)
    return fresh, sources, {t["unit"]:t for t in readiness["targets"]}


def imply(a,b):
    return either([neg(a),b])


class Predicate:
    """Finite state/step interpretation only. Other domains fail explicitly."""
    def __init__(self, base, q, sources):
        self.base,self.q,self.sources = base,q,sources
        self.obs = {o["id"]:o for o in q["beta"]}
        self.criteria = {c["node"]:c for c in q["phi"]}
        self.unit = sources.units[q["unit"]]
        self.path = self.unit["locations"]
        self.at = {v:k for k,v in self.path.items()}
        self.strength = {a["norm_pointer"]:a["anchor"]["keyword"] for a in self.unit["norm_bindings"]}
        strengths = set(self.strength.values())
        self.advisory = strengths <= {"SHOULD","SHOULD_NOT","RECOMMENDED","NOT_RECOMMENDED"}
        require(q["over"] in {"steps","reachable_states"},q["unit"],"requires a path, capability, or policy method")
        require(all(set(c["kinds"]) <= {"State","Transition"} for c in q["phi"]),q["unit"],
                "unsupported criterion kind in whole requirement")
        require(self.advisory or strengths <= {"MUST","MUST_NOT","REQUIRED","SHALL","SHALL_NOT"},q["unit"],
                "mixed strengths or permission need a scoped normative judgement")
        self.step = q["over"] == "steps"

    def test(self, term, env, here, body):
        if not isinstance(term,list):
            return self.base.term(term,env,"Post:Bag")
        op,args = term[0],term[1:]
        if op == "body":
            return body[:2]
        if op == "obs":
            o = self.obs[args[0]]
            require(o["at"] in ({"pre","post","event"} if self.step else {"state"}),
                    here,"observation needs an unambiguous state/step sampling boundary")
            require(self.sources.agrees(o["node"],o["term"]),o["node"],"C1 observation disagreement")
            return self.base.term(o["term"],env,"Pre:Bag" if o["at"] == "pre" else "Post:Bag","Labels:Bag")
        if op == "child":
            return self.expr(args[0],env)[:2]
        vals,defs = zip(*(self.test(a,env,here,body) for a in args)) if args else ((),())
        if op in {"and","or","not"}:
            v = both(vals) if op == "and" else either(vals) if op == "or" else neg(vals[0])
        elif op in {"eq","lt","le","gt","ge"}:
            sym = {"eq":"==","lt":"<","le":"<=","gt":">","ge":">="}[op]
            v = f"({vals[0]} {sym} {vals[1]})"
        else:
            raise ValueError(f"{here}: unsupported satisfaction operator {op}")
        return v,both(defs)

    def expr(self, key, env):
        data = self.sources.nodes[key]["data"]
        kind = data["kind"]
        path = self.path[key]
        child = lambda suffix,scope: self.expr(self.at[path+suffix],scope)
        no = ("true","true","false")
        if kind in {"scope","quantify"}:
            if kind == "scope":
                names = list(data["bindings"])
                decls = [self.sources.nodes[key]["env"][n] for n in names]
                cond_paths = [f"/context/{i}" for i in range(len(data["context"]))]
            else:
                names = [data["variable"]["name"]]
                decls = [self.sources.nodes[key]["env"][names[0]]]
                cond_paths = ["/restriction"] if data["restriction"] is not None else []
            domains = []
            for decl in decls:
                sort = self.sources.bindings.get(decl,{}).get("symbol")
                require(sort in self.base.domain,decl,"missing finite scenario domain")
                if kind == "scope" and decl in self.base.scenario.get("referents", {}):
                    value = self.base.ground(self.base.scenario["referents"][decl],sort)
                    require(value in self.base.domain[sort],decl,"referent outside its scenario domain")
                    domains.append([value])
                else:
                    require(kind != "scope" or key == self.q["T"] or len(self.base.domain[sort]) == 1,decl,
                            "nested scope needs one contextual referent; an S2 scope does not quantify")
                    domains.append(self.base.domain[sort])
            exists = kind == "quantify" and data["quantifier"] == "exists"
            rows = []
            for values in combinations(domains):
                local = env | dict(zip(names,values))
                cond, definitions = [], []
                for suffix in cond_paths:
                    row = child(suffix,local)
                    mode = (background_mode(self.criteria.get(self.at[path+suffix]),self.obs)
                            if kind == "scope" else "applicability")
                    require(mode != "unresolved",key,"unresolved meaning of background fact")
                    if mode == "definition":
                        definitions.append(both([row[0],row[1]]))
                    else:
                        cond.append(row)
                ok = both([v for v,_,_ in cond])
                val,defined,active = child("/body",local)
                rows.append((both([ok,val]) if exists else imply(ok,val),
                             both([*(d for _,d,_ in cond),*definitions,imply(ok,defined)]),both([ok,active])))
            body = ((either if exists else both)([v for v,_,_ in rows]),
                    both([d for _,d,_ in rows]),either([a for _,_,a in rows]))
        elif kind == "op":
            op = data["name"]
            if op in {"all","any"}:
                rows = [child(f"/args/items/{i}",env) for i in range(len(data["args"]["items"]))]
                body = ((both if op=="all" else either)([v for v,_,_ in rows]),both([d for _,d,_ in rows]),
                        either([a for _,_,a in rows]))
            elif op in {"norm","not"}:
                val,defined,active = child("/args/body",env)
                negative = op=="not" or self.strength.get(path) in {"MUST_NOT","SHALL_NOT","SHOULD_NOT","NOT_RECOMMENDED"}
                body = (neg(val) if negative else val,defined,"true" if op=="norm" else active)
            elif op in {"when","requires"}:
                a,d,_ = child("/args/condition" if op=="when" else "/args/body",env)
                b,f,active = child("/args/body" if op=="when" else "/args/condition",env)
                body = (imply(a,b),both([d,imply(a,f)]),both([a,active]))
            else:
                raise ValueError(f"{key}: {op} requires a path interpretation")
        else:
            body = no
        criterion = self.criteria.get(key)
        if criterion is not None:
            require(criterion["test"] is not None,key,"unresolved local criterion")
            val,defined = self.test(criterion["test"],env,key,body)
            return val,defined,body[2]
        require(kind in {"scope","quantify","op"},key,"missing atomic criterion")
        return body


def verify_saved(saved, scenario, folder, *, maude="maude", timeout=60):
    require(isinstance(scenario,dict) and scenario.get("schema_version") == "s4-scenario/v1",
            "scenario","expected s4-scenario/v1")
    require(set(scenario) <= {"schema_version","domains","inputs","fresh_pools","initial","targets","referents"},
            "scenario","unknown scenario field")
    model,sources,targets = checked_model(saved)
    require(isinstance(scenario.get("referents",{}),dict) and
            all(k in sources.nodes and sources.nodes[k]["kind"] == "declaration" for k in scenario.get("referents",{})),
            "referents","expected local declaration handles")
    base = Base(model,scenario)
    selected = scenario.get("targets",list(targets))
    require(isinstance(selected,list) and selected and all(isinstance(x,str) and x in targets for x in selected)
            and len(set(selected)) == len(selected),"targets","expected distinct known whole requirements")
    results = {}
    commands = []
    checks = []
    for i,q in enumerate(model["C"]):
        uid = q["unit"]
        if uid not in selected:
            continue
        target = targets[uid]
        relevant = {uid, *target["dependencies"]}
        external = sorted({v for k in relevant for v in model["verification_inputs"].get(k, [])
                           if not v.startswith(("input:", "fresh:"))})
        row = results[uid] = {"model_gaps":target["gaps"], "external_inputs_unconfirmed":external,
                              "verification_confirmed":False}
        try:
            blockers = sorted(relevant & base.rule_gaps.keys())
            require(not blockers,uid,"missing executable rules or scenario inputs: "+", ".join(blockers))
            pred = Predicate(base,q,sources)
            for key, values in target["gaps"].items():
                if key in sources.nodes:
                    raise ValueError(f"{key}: {values[0]}")
            value,defined,active = pred.expr(q["T"],{})
            stepped = "Step:Bool" if pred.step else "true"
            pattern = "world(Step:Bool,Pre:Bag,Labels:Bag,Post:Bag,Pool:Bag)"
            row["strength_class"] = "recommendation" if pred.advisory else "mandatory"
            expressions = (("undefined",both([stepped,neg(defined)])),
                           ("applicable",both([stepped,defined,active])),
                           ("violation",both([stepped,defined,neg(value)])))
            for label,expr in expressions:
                name = f"q{i}{label}"
                base.lines.extend([f"op {name} : World -> Bool .",f"eq {name}({pattern}) = {expr} ."])
                commands.append(f"search [1] in S3BASE : init =>* W:World such that {name}(W:World) = true .")
                checks.append((uid,label))
        except (ValueError,KeyError) as exc:
            row.update(status="unsupported",reason=str(exc))
    module = base.module()
    path = folder / "model.maude"
    path.write_text(module+"\n".join(commands+["quit",""]),encoding="utf-8")
    symbols = {"symbols":base.names, "atoms":[{"sort":s,"value":v,"maude":a} for (s,v),a in base.atoms.items()],
               "rules":{f"r{i}":r["id"] for i,r in enumerate(base.rules)}}
    (folder/"symbols.json").write_text(json.dumps(symbols,ensure_ascii=False,indent=2)+"\n")
    try:
        proc = subprocess.run([maude,"-no-banner","-no-advise","-no-wrap",str(path.resolve())],
                              capture_output=True,text=True,timeout=timeout,check=False)
        raw = proc.stdout+"\n"+proc.stderr
        healthy = proc.returncode == 0 and not re.search(r"(?im)^\s*(warning|error|advisory):",raw)
    except (OSError,subprocess.TimeoutExpired) as exc:
        stdout = getattr(exc,"stdout",None) or b""
        raw = (stdout.decode(errors="replace") if isinstance(stdout,bytes) else stdout)+"\n"+str(exc)
        healthy = False
    (folder/"maude-output.txt").write_text(raw,encoding="utf-8")
    chunks = re.split(r"(?m)^search\s",raw)[1:]
    for i,(uid,label) in enumerate(checks):
        row = results[uid]
        chunk = chunks[i] if i < len(chunks) else ""
        found = re.search(r"Solution 1 \(state (\d+)\)",chunk)
        none = "No solution." in chunk
        row.setdefault("searches",{})[label] = ("witness" if found else "exhausted" if none else "inconclusive")
        if found:
            match = re.search(r"(?m)^W:World --> (.*)$",chunk)
            row.setdefault("witnesses",{})[label] = {"state":int(found[1]),"world":match[1] if match else None}
    for row in results.values():
        if "searches" not in row:
            continue
        r = row["searches"]
        if not healthy or "inconclusive" in r.values():
            row["status"] = "inconclusive"
        elif r["undefined"] == "witness":
            row["status"] = "undefined_observation"
        elif r["violation"] == "witness":
            row["status"] = "counterexample" if row["strength_class"] == "mandatory" else "recommendation_deviation"
        elif r["applicable"] != "witness":
            row["status"] = "inapplicable"
        else:
            row["status"] = "satisfied_in_scenario"
        row["verification_confirmed"] = healthy and row["status"] in {
            "counterexample","recommendation_deviation","satisfied_in_scenario"} and not (
                row["model_gaps"] or row["external_inputs_unconfirmed"])
    return {"schema_version":"s4-verification/v1","status":"executed" if healthy and commands else
            "unsupported" if healthy else "inconclusive","rule_gaps":base.rule_gaps,"targets":results}
