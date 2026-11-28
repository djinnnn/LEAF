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
    def execute(self, replies, **kwargs):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "input.json"
            path.write_text(json.dumps(example()))
            backend = Replay(replies)
            model, readiness = run_s3(path, backend, **kwargs)
        self.assertEqual(len(backend.inputs), 3)
        self.assertIn("rules", backend.inputs[2])
        return model, readiness["targets"][0]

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
        self.assertTrue(supplied["verification_ready"])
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


if __name__ == "__main__":
    unittest.main()
