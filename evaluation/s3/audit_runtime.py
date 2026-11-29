"""Compare generated and hand-modeled anchors and replay supplied scenarios and observations."""
import argparse
import csv
import json
from pathlib import Path
import shutil
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT))
from scripts.run_s4 import main as run_s4
from src.s3.model_sources import Sources
from src.s3.path_semantics import interpret_path
from src.s3.runtime import index_structure
from src.s3.s2_input import read_s2_result


def load(path):
    return json.loads(path.read_text())


def save(path,value):
    with path.open("x") as stream:
        json.dump(value,stream,ensure_ascii=False,indent=2)
        stream.write("\n")


def probe(case,q,sources):
    def observe(observation,i,env):
        name = observation["id"]
        value = case["steps"][i].get(name,case["constant"].get(name))
        if value is None and name in case["closed_observations"]:
            return False
        if isinstance(value,list):
            return any(all(env.get(k)==v for k,v in criteria.items()) for criteria in value)
        return value
    result = interpret_path(q,sources,len(case["steps"]),observe=observe,
                            referent=lambda decl,i,env:case["referents"].get(decl),
                            domain=lambda decl,i,env:case["domains"].get(decl),complete=case["complete"])
    return {"case":case["name"],"source":"supplied observation trace","expected":case["expected"],
            "agrees":result["mandatory_on_path"] is case["expected"],**result}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run",type=Path)
    parser.add_argument("--manual-anchors",type=Path,required=True)
    parser.add_argument("--cases",type=Path,help="copy supplied scenario and observation inputs into a fresh run")
    args = parser.parse_args()
    with args.manual_anchors.open() as f:
        manual = {r["anchor"]:r for r in csv.DictReader(f,delimiter="\t")}
    summary = []
    for delivery in sorted(args.run.glob("*/delivery.json")):
        folder = delivery.parent
        if args.cases:
            supplied = args.cases / folder.name
            for source in [*sorted(supplied.glob("scenario*.json")),*supplied.glob("observation-cases.json")]:
                target = folder / source.name
                with source.open("rb") as inp, target.open("xb") as out:
                    shutil.copyfileobj(inp,out)
        snapshot = load(delivery)
        model = snapshot["model"]
        readiness = {t["unit"]:t for t in snapshot["readiness"]["targets"]}
        pairing, evaluations, checks = [],[],{}
        sources = Sources(index_structure(read_s2_result(folder/"s2.json")))
        reqs = {q["unit"]:q for q in model["C"]}
        for uid,q in reqs.items():
            for a,ready in zip(q["anchors"],readiness[uid]["anchors"]):
                assert a["anchor"] == ready["anchor"]
                reference = manual.get(a["anchor"])
                pairing.append({"anchor":a["anchor"],"source_unit":model["sources"][uid]["unit_pointer"],
                                "strength":a["strength"],"hand_model":reference,
                                "observations":[o for o in q["beta"] if o["node"] in a["context"]],
                                "criteria":[c for c in q["phi"] if c["node"] in a["context"]],
                                "modeling_ready":ready["modeling_ready"],"gaps":ready["gaps"]})
        save(folder/"anchor-comparison.json",pairing)
        for scenario in sorted(folder.glob("scenario*.json")):
            out = folder / ("s4-"+scenario.stem)
            run_s4([str(delivery),"--scenario-file",str(scenario),"--output-dir",str(out)])
            report = load(out/"verification.json")
            checks[scenario.name] = {"status":report["status"],"targets":{k:v["status"] for k,v in report.get("targets",{}).items()}}
        path_cases = folder/"observation-cases.json"
        if path_cases.exists():
            evaluations = [probe(case,reqs[case["unit"]],sources) for case in load(path_cases)]
            save(folder/"path-observations.json",evaluations)
        summary.append({"section":folder.name,"units":len(reqs),"anchors":len(pairing),
                        "matched_hand_anchors":sum(a["hand_model"] is not None for a in pairing),
                        "definitions":len(model["B"]["definitions"]),"rules":len(model["B"]["rules"]),
                        "executable_rules":sum(r["executable"] for r in model["B"]["rules"]),
                        "ready_anchors":sum(a["modeling_ready"] for a in pairing),"maude":checks,
                        "trace_agreement":[(r["case"],r["agrees"]) for r in evaluations]})
    save(args.run/"comparison.json",summary)


if __name__ == "__main__":
    main()
