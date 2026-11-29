"""Exercise the public S3 path with reproducible provider responses."""

from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from src.llm_backend import LLMResponse
from src.s3.runtime import GenerationError, run_s3


def example():
    ref = {"kind": "ref", "name": "item"}
    def call(name):
        return {"kind": "call", "name": name, "args": {"item": ref}}
    norm = {"kind": "op", "name": "norm", "anchor_id": "a", "args": {"body": call("store")}}
    tree = {"kind": "scope", "bindings": {"item": "record"}, "context": [],
            "body": {"kind": "op", "name": "when", "args": {"condition": call("receive"), "body": norm}}}
    anchor = {"id": "a", "keyword": "MUST", "block_id": "b", "start_offset": 4, "end_offset": 8}
    run = {"target": {"section": {"id": "s"}, "anchors": [anchor]}, "delivered": True,
           "candidate": {"semantic_units": [{"requirement": tree, "issues": [],
                          "evidence": [{"path": "/requirement", "source_id": "b", "quote": "MUST store"}]}]}}
    return {"stage": "S2", "variant": "section", "document_id": "example", "runs": [run]}


def proposals():
    role = {"name": "item", "sort": "Record"}
    def symbol(name, kind, result):
        return {"id": name, "kind": kind, "result": result, "params": [] if kind == "sort" else [role],
                "equation": None, "key": None, "meaning": name}
    defs = [symbol("Record", "sort", "Record"), symbol("Pending", "fact", "Fact"),
            symbol("Received", "event", "Event"), symbol("Stored", "event", "Event")]
    bindings = [{"node": "u0.v0", "symbol": "Record", "roles": []},
                {"node": "u0.n2", "symbol": "Received", "roles": [{"role": "item", "node": "u0.n3"}]},
                {"node": "u0.n5", "symbol": "Stored", "roles": [{"role": "item", "node": "u0.n6"}]}]
    fact = ["Pending", "$item"]
    rules = [
        {"id": "receive", "P": [{**role, "source": "input"}], "M": [], "G": True,
         "L": [["Received", "$item"]], "E": {"consume": [], "produce": [fact]}, "basis": ["u0.e0"]},
        {"id": "store", "P": [{**role, "source": "match"}], "M": [fact], "G": True,
         "L": [["Stored", "$item"]], "E": {"consume": [fact], "produce": []}, "basis": ["u0.e0"]}]
    q = {"unit": "u0", "over": "contexts",
         "beta": [{"id": name, "node": node, "at": "event", "term": ["on", [name, "$item"]]}
                                 for name, node in [("Received", "u0.n2"), ("Stored", "u0.n5")]],
         "phi": [{"node": "u0.n0", "kinds": ["Path"], "test": ["all_paths", ["always", ["body"]]]},
                 {"node": "u0.n2", "kinds": ["Transition"], "test": ["obs", "Received"]},
                 {"node": "u0.n5", "kinds": ["Path"], "test": ["eventually", ["obs", "Stored"]]}]}
    for rule, node in zip(rules, ("u0.n2", "u0.n5")):
        rule["basis"].append({"node": node, "location": "/L/0",
                              "variables": [{"declaration": "u0.v0", "parameter": "item"}]})
    return [{"definitions": defs, "bindings": bindings, "notes": []},
            {"rules": rules, "notes": []}, {"requirements": [q], "notes": []}]


class Replay:
    def __init__(self, replies):
        self.replies = iter(replies)
        self.inputs = []

    def generate(self, messages, *, response_schema):
        self.inputs.append(json.loads(messages[-1].content))
        return LLMResponse(json.dumps(next(self.replies)), "fixture")


class RuntimeTest(unittest.TestCase):
    def execute(self, replies, *, s2=None, **kwargs):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "input.json"
            path.write_text(json.dumps(s2 or example()))
            backend = Replay(replies)
            model, readiness = run_s3(path, backend, **kwargs)
        self.assertEqual(len(backend.inputs), 3)
        self.assertIn("rules", backend.inputs[2])
        return model, readiness["targets"][0]

    def test_support_definition_can_be_introduced_and_reused_by_behavior(self):
        stages = proposals()
        pending = next(d for d in stages[0]["definitions"] if d["id"] == "Pending")
        pending["meaning"] = "Holds the identity received at u0.n2 for later storage at u0.n5."
        note = {"target": "Pending", "kind": "assumption",
                "value": "Each receipt leaves one pending item available to the storage step."}
        stages[0]["notes"].append(note)
        first, _ = self.execute(stages)
        self.assertNotIn("Pending", [b.get("symbol") for b in first["bindings"]])
        self.assertEqual(first["assumptions"]["Pending"], [note["value"]])

        shared = {"definitions": first["B"]["definitions"], "notes": [note]}
        next_stages = proposals()
        next_stages[0]["definitions"] = []
        backend = Replay(next_stages)
        with TemporaryDirectory() as folder:
            path = Path(folder) / "input.json"
            path.write_text(json.dumps(example()))
            reused, _ = run_s3(path, backend, shared_definitions=shared)

        c1, c2, c3 = backend.inputs
        self.assertEqual(c1["shared_definitions"], shared)
        self.assertEqual(c2["definitions"], shared["definitions"])
        self.assertEqual(c2["definition_notes"], [note])
        self.assertEqual(c3["rules"], next_stages[1]["rules"])
        self.assertEqual(reused["B"], first["B"])
        receive, store = reused["B"]["rules"]
        item = [["Pending", "$item"]]
        self.assertEqual(receive["E"]["produce"], item)
        self.assertEqual(store["M"], item)
        self.assertEqual(store["E"]["consume"], item)
        self.assertTrue(receive["executable"] and store["executable"])

    def test_shared_symbol_source_tree_and_separate_readiness(self):
        stages = proposals()
        shared = [stages[0]["definitions"].pop(0)]
        model, target = self.execute(stages, shared_definitions=shared)
        self.assertEqual(model["sources"]["u0"]["unit"]["requirement"],
                         example()["runs"][0]["candidate"]["semantic_units"][0]["requirement"])
        self.assertEqual(model["sources"]["u0"]["norm_bindings"][0]["anchor"]["keyword"], "MUST")
        self.assertEqual(model["sources"]["u0"]["locations"][model["C"][0]["T"]], "/requirement")
        self.assertTrue(all(r["executable"] for r in model["B"]["rules"]))
        self.assertTrue(target["modeling_ready"])
        self.assertFalse(target["verification_ready"])
        _, supplied = self.execute(stages, shared_definitions=shared, verification={
            "u0": {"scenario": "case-1", "methods": ["ltl"], "inputs": {"input:receive.item": "case-1/items"}}})
        self.assertTrue(supplied["verification_conditions_declared"])
        self.assertEqual(supplied["verification_status"], "awaiting_s4")
        self.assertFalse(supplied["verification_ready"])
        _, witness_only = self.execute(stages, shared_definitions=shared, verification={
            "u0": {"scenario": "case-1", "methods": ["reachability"]}})
        self.assertFalse(witness_only["verification_ready"])

    def test_unknown_indirect_rule_restricts_path_check(self):
        stages = proposals()
        stages[1]["rules"].append({"id": "background", "P": [], "M": [], "G": None,
                                   "E": None, "L": [], "basis": ["u0.e0"]})
        model, target = self.execute(stages)
        self.assertEqual([r["executable"] for r in model["B"]["rules"]], [True, True, False])
        self.assertIn("background", target["gaps"])
        self.assertFalse(target["modeling_ready"])

    def test_observation_gap_cannot_disable_protocol_steps(self):
        stages = proposals()
        stages[2]["notes"] = [{"target": "Pending", "kind": "gap", "value": "observer boundary unresolved"}]
        model, target = self.execute(stages)
        self.assertTrue(all(r["executable"] for r in model["B"]["rules"]))
        self.assertIn("Pending", target["gaps"])
        self.assertFalse(target["modeling_ready"])

    def test_invalid_proposals_are_reported(self):
        stages = proposals()
        broken = deepcopy(stages)
        broken[1]["rules"][1]["L"] = [["Stored", True]]
        with self.assertRaisesRegex(GenerationError, "C2.*expected Record"):
            self.execute(broken)
        stages[2]["requirements"][0]["phi"][0]["test"] = ["obs", "Stored"]
        with self.assertRaisesRegex(GenerationError, "preserve the original"):
            self.execute(stages)

    def test_binding_coverage_roles_and_inline_alternative(self):
        stages = proposals()
        stages[0]["bindings"].pop()
        model, target = self.execute(stages)
        self.assertIn("missing C1 interpretation", model["gaps"]["u0.n5"])
        self.assertFalse(target["modeling_ready"])
        stages = proposals()
        stages[0]["bindings"][-1]["roles"] = []
        with self.assertRaisesRegex(GenerationError, "C1.*missing signature roles"):
            self.execute(stages)
        stages[0]["bindings"][-1] = {"node":"u0.n5","inline":["on",["Stored","$item"]]}
        self.assertTrue(self.execute(stages)[1]["modeling_ready"])
        stages[0]["bindings"].append(proposals()[0]["bindings"][-1])
        self.assertTrue(self.execute(stages)[1]["modeling_ready"])

    def test_same_sort_other_object_is_a_different_observation(self):
        data = example()
        data["runs"][0]["candidate"]["semantic_units"][0]["requirement"]["bindings"]["other"] = "record"
        stages = proposals()
        stages[0]["bindings"].append({"node":"u0.v1","symbol":"Record","roles":[]})
        stages[2]["requirements"][0]["beta"][-1]["term"] = ["on",["Stored","$other"]]
        self.assertIn("u0.n5", self.execute(stages,s2=data)[1]["gaps"])
        rule = stages[1]["rules"][1]
        rule["P"].append({"name":"other","sort":"Record","source":"input"})
        rule["L"][0][1] = "$other"
        self.assertFalse(self.execute(stages,s2=data)[0]["B"]["rules"][1]["executable"])

    def test_cross_stage_denotation_includes_arguments_and_pure_equations(self):
        stages = proposals()
        same = {"id":"SameRecord","kind":"function","result":"Record","params":[{"name":"r","sort":"Record"}],
                "key":None,"equation":"$r","meaning":"identity"}
        stages[0]["definitions"].append(same)
        stages[2]["requirements"][0]["beta"][-1]["term"] = ["on",["Stored",["SameRecord","$item"]]]
        self.assertTrue(self.execute(stages)[1]["modeling_ready"])
        stages[2]["requirements"][0]["beta"][-1]["term"] = ["on",["Received","$item"]]
        self.assertIn("u0.n5",self.execute(stages)[1]["gaps"])
        stages = proposals()
        stages[1]["rules"][1]["L"] = [["Received","$item"]]
        model, target = self.execute(stages)
        self.assertFalse(model["B"]["rules"][1]["executable"])
        self.assertFalse(target["modeling_ready"])

    def test_local_path_quantifier_and_reversed_predicate(self):
        stages = proposals()
        leaf = stages[2]["requirements"][0]["phi"][-1]
        leaf["test"] = ["all_paths",leaf["test"]]
        with self.assertRaisesRegex(GenerationError, "local all_paths"):
            self.execute(stages)
        leaf["test"] = ["not",["obs","Stored"]]
        self.assertFalse(self.execute(stages)[1]["modeling_ready"])

    def test_two_norms_share_trigger_and_have_independent_readiness(self):
        s2 = example()
        run = s2["runs"][0]
        args = run["candidate"]["semantic_units"][0]["requirement"]["body"]["args"]
        good = args["body"]
        other = deepcopy(good)
        other["anchor_id"] = "b"
        other["args"]["body"]["name"] = "archive"
        args["body"] = {"kind":"op","name":"all","args":{"items":[good,other]}}
        run["target"]["anchors"].append({**run["target"]["anchors"][0],"id":"b","keyword":"MAY"})
        stages = proposals()
        stages[0]["bindings"][-1].update(node="u0.n6",roles=[{"role":"item","node":"u0.n7"}])
        stages[1]["rules"][1]["basis"][1]["node"] = "u0.n6"
        q = stages[2]["requirements"][0]
        q["over"] = "steps"
        q["phi"] = q["phi"][1:]
        q["beta"][1]["node"] = q["phi"][1]["node"] = "u0.n6"
        q["phi"][1].update(kinds=["Transition"],test=["obs","Stored"])
        q["phi"].append({"node":"u0.n9","kinds":["Transition"],"test":None})
        model,target = self.execute(stages,s2=s2)
        self.assertEqual([a["modeling_ready"] for a in target["anchors"]],[True,False])
        self.assertEqual([a["strength"] for a in target["anchors"]],["MUST","MAY"])
        self.assertTrue(all("u0.n2" in a["context"] for a in model["C"][0]["anchors"]))
        self.assertFalse(target["modeling_ready"])


if __name__ == "__main__":
    unittest.main()
