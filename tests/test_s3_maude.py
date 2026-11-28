"""Exercise saved-model interchange, native rewriting and contextual path sampling."""
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
import unittest

from test_s3_runtime import example, proposals, Replay
from src.s3.model_sources import Sources
from src.s3.path_semantics import interpret_path
from src.s3.runtime import run_s3
from src.s3.semantic_structure import index_unit_structure

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT / "src/formal-synthesis"))
from model_checks import verify_saved


def boundary(folder, extra=None, guard=True, events=True):
    stages = proposals()
    fact = {"id":"ItemStatus","kind":"fact","result":"Fact","key":["item"],"equation":None,"meaning":"status",
            "params":[{"name":"item","sort":"Record"},{"name":"flag","sort":"Bool"}]}
    stages[0]["definitions"].append(fact)
    value = ["get","ItemStatus","flag","$item"]
    stages[0]["bindings"][-1] = {"node":"u0.n5","inline":value}
    rule = stages[1]["rules"][0]
    rule.update(M=[],G=guard,E={"consume":[],"produce":[]})
    if not events:
        rule.update(L=[],basis=["u0.e0"])
    stages[1]["rules"] = [rule,*(extra or [])]
    q = stages[2]["requirements"][0]
    q["over"] = "steps"
    q["phi"] = q["phi"][1:]
    q["phi"][-1].update(kinds=["Transition"],test=["obs","Stored"])
    q["beta"][-1].update(at="pre",term=value)
    input_path = folder / "s2.json"
    input_path.write_text(json.dumps(example()))
    m,_ = run_s3(input_path,Replay(stages))
    out = folder / "delivery.json"
    out.write_text(json.dumps({"stage":"S3","model":m}))
    return json.loads(out.read_text())


@unittest.skipUnless(shutil.which("maude"),"requires Maude")
class SavedModelTest(unittest.TestCase):
    def run_case(self, model, folder, initial, **options):
        obj = {"atom":"i"}
        case = dict(schema_version="s4-scenario/v1",domains={"Record":[obj]},initial=initial,**options)
        folder.mkdir()
        return verify_saved(model,case,folder)

    def test_positive_counterexample_missing_get_and_invalid_scenario(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            model = boundary(root)
            item = {"atom":"i"}
            for flag,status in ((True,"satisfied_in_scenario"),(False,"counterexample")):
                report = self.run_case(model,root/str(flag),[["ItemStatus",item,flag]])["targets"]["u0"]
                self.assertEqual(report["status"],status)
                self.assertTrue(report["verification_confirmed"])
                self.assertEqual(report["searches"]["applicable"],"witness")
            undefined = self.run_case(model,root/"missing",[])["targets"]["u0"]
            self.assertEqual(undefined["status"],"undefined_observation")
            with self.assertRaisesRegex(ValueError,"duplicate initial fact key"):
                self.run_case(model,root/"duplicate",[["ItemStatus",item,True],["ItemStatus",item,False]])

    def test_key_alias_and_overconsumption_do_not_enable_a_step(self):
        item = {"atom":"i"}
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            m = boundary(root)
            rule = m["model"]["B"]["rules"][0]
            rule["P"].append({"name":"alias","sort":"Record","source":"input"})
            rule["E"]["produce"] = [["ItemStatus","$item",True],["ItemStatus","$alias",False]]
            q = self.run_case(m,root/"alias",[])["targets"]["u0"]
            self.assertEqual(q["status"],"inapplicable")
            rule["E"] = {"consume":[["ItemStatus","$item",True]],"produce":[]}
            with self.assertRaisesRegex(ValueError,"consumption exceeds"):
                self.run_case(m,root/"consume",[["ItemStatus",item,True]])

    def test_fresh_distinct_and_undefined_rule_guard(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            m = boundary(root,guard=["get","ItemStatus","flag","$item"])
            self.assertEqual(self.run_case(m,root/"missing",[])["targets"]["u0"]["status"],"inapplicable")
            r = m["model"]["B"]["rules"][0]
            r["P"] += [{"name":n,"sort":"Record","source":"fresh"} for n in ("new1","new2")]
            init = [["ItemStatus",{"atom":"i"},True]]
            opts = {"fresh_pools":{"Record":[{"atom":"j"}]}}
            self.assertEqual(self.run_case(m,root/"one",init,**opts)["targets"]["u0"]["status"],"inapplicable")
            opts["fresh_pools"]["Record"].append({"atom":"k"})
            self.assertEqual(self.run_case(m,root/"two",init,**opts)["targets"]["u0"]["status"],"satisfied_in_scenario")


class FailurePathTest(unittest.TestCase):
    def test_false_background_definition_cannot_vacuously_satisfy_requirement(self):
        tree = example()["runs"][0]["candidate"]["semantic_units"][0]
        req = tree["requirement"]
        req["context"] = [req["body"]["args"]["condition"]]
        entry = {"unit":tree,"section_id":"example","unit_pointer":"/unit","norm_bindings":[]}
        sources = Sources([index_unit_structure(entry,[],with_scopes=True)])
        loc = {v:k for k,v in sources.units["u0"]["locations"].items()}
        bg = loc["/requirement/context/0"]
        root = sources.roots["u0"]
        q = {"unit":"u0","T":root,"over":"steps","beta":[{"id":"background","node":bg,"term":False,"at":"pre"}],
             "phi":[{"node":bg,"context":"definition","test":["obs","background"]}]}
        def check():
            return interpret_path(q,sources,1,observe=lambda *a:False,referent=lambda *a:"item",
                                  domain=lambda *a:[],complete=True)
        self.assertIsNone(check()["mandatory_on_path"])
        q["phi"][0]["context"] = "applicability"
        self.assertTrue(check()["mandatory_on_path"])

    def test_real_failure_tree_samples_prestate_at_each_trigger(self):
        case = json.loads((ROOT/"tests/fixtures/s2/rfc9250-failure-path.json").read_text())
        q, source = case["requirement"],case["source"]
        sources = Sources([])
        sources._unit(q["unit"],index_unit_structure(source,source["norm_bindings"],with_scopes=True))
        def observe(b,i,env):
            if b["id"] == "failure":
                self.assertEqual(b["at"],"event")
                return i in {0,2}
            t = env["transaction"]
            if b["id"] == "in_progress":
                self.assertEqual(b["at"],"pre")
                return (i,t) in {(0,"a"),(2,"b")}
            return (i,t) in {(1,"a"),(3,"b")}
        def check(length,complete):
            return interpret_path(q,sources,length,observe=observe,referent=lambda *a:"connection",
                                  domain=lambda *a:["a","b"],complete=complete)
        self.assertIsNone(check(3,False)["mandatory_on_path"])
        self.assertFalse(check(3,True)["mandatory_on_path"])
        satisfied = check(4,True)
        self.assertTrue(satisfied["mandatory_on_path"])
        self.assertEqual([(r["entry"],r["objects"]["transaction"]) for r in satisfied["instances"]],[(0,"a"),(2,"b")])
