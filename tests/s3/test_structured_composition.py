"""Regression tests for source preservation and unsafe composition acceptance."""

import sys as _sys
from pathlib import Path as _Path
_TEST_ROOT = _Path(__file__).resolve().parents[2]
for _folder in ("src", "src/requirement-extraction", "src/retrieval", "src/rfc-preprocessor", "src/s3", "evaluation/s3", "src/formal-synthesis", "scripts"):
    _sys.path.insert(0, str(_TEST_ROOT / _folder))


import copy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
for folder in ("src", "src/s3", "evaluation/s3", "scripts"):
    sys.path.insert(0, str(ROOT / folder))

from structured_input import STRUCTURED_OUTPUT_SCHEMA, index_unit, load_structured, expression
from structured_composition import compose_structured, validate_composition
from composition_input import compact_input
from llm_backend import LLMResponse
# 从新位置加载对应阶段的脚本。
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts/s3"))

import propose_relations


def ref(name):
    return {"kind": "ref", "name": name}


def call(name, **args):
    return {"kind": "call", "name": name, "args": args}


def op(name, **args):
    return {"kind": "op", "name": name, "args": args}


def make_unit(uid="a:U1"):
    return {
        "semantic_unit_id": uid,
        "provenance": {"anchor_id": "a", "source_block_id": "b",
                       "source_section_id": "s", "normative_keyword": "MUST",
                       "used_context_ids": []},
        "requirement": {"kind": "scope", "bindings": {"t": "transaction"},
                        "context": [],
                        "body": op("norm", body=call("abandon", transaction=ref("t")))},
        "evidence": [{"path": "/requirement", "source_id": "b",
                      "quote": "The transaction MUST be abandoned."}],
        "issues": [],
    }


def packet(unit=None):
    unit = unit or make_unit()
    indexed = index_unit(unit, "u0")
    return {"units": [unit], "nodes": indexed["nodes"], "bindings": indexed["bindings"],
            "roots": [indexed["root"]],
            "sources": [{"source_id": "b", "text": "The transaction MUST be abandoned."}]}


def output(p):
    calls = [n for n in p["nodes"] if n["kind"] == "call"]
    return {
        "annotations": [{"node": n["id"], "category": "action", "meaning": n["name"]} for n in calls],
        "links": [],
        "behaviors": [{"id": "behavior", "operation": calls[0]["id"],
                       "constraint_refs": [], "unresolved": ["Operation contract is not supplied."]}],
        "coverage": [{"unit_id": p["units"][0]["semantic_unit_id"], "disposition": "partial",
                      "targets": ["behavior"], "residual": "Effects are not established."}],
        "unresolved": [],
    }


class FakeBackend:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.requests = []

    def generate(self, messages, **kwargs):
        self.requests.append(messages)
        r = next(self.responses)
        return LLMResponse(content=r if isinstance(r, str) else json.dumps(r), model="fake")


class ScopeTests(unittest.TestCase):
    def test_index_preserves_tree_and_nested_normative_frames(self):
        u = make_unit()
        u["requirement"]["body"] = op("when", condition=call("fails", transaction=ref("t")),
            body=op("norm", body=op("any", items=[
                op("all", items=[call("queue", transaction=ref("t")),
                    op("only_after", body=call("process", transaction=ref("t")),
                       event=call("handshake", transaction=ref("t")))]),
                call("close", transaction=ref("t"))])))
        before = copy.deepcopy(u)
        p = packet(u)
        self.assertEqual(u, before)
        process = next(n for n in p["nodes"] if n.get("name") == "process")
        by_id = {n["id"]: n for n in p["nodes"]}
        self.assertEqual([by_id[i].get("name") for i in process["ancestors"]],
                         [None, "when", "norm", "any", "all", "only_after"])
        self.assertEqual(expression(p, process["id"]), call("process", transaction=ref("t")))

    def test_equal_local_names_do_not_share_declarations(self):
        a, b = index_unit(make_unit("a"), "u0"), index_unit(make_unit("b"), "u1")
        self.assertNotEqual(a["bindings"][0]["id"], b["bindings"][0]["id"])
        for part in (a, b):
            refs = [n for n in part["nodes"] if n["kind"] == "ref"]
            self.assertTrue(all(n["declaration"] == part["bindings"][0]["id"] for n in refs))

    def test_quantifier_restriction_is_retained_and_not_atomic_effect(self):
        u = make_unit()
        u["requirement"] = {"kind": "quantify", "quantifier": "forall",
            "variable": {"name": "t", "concept": "transaction"},
            "restriction": call("in_progress", transaction=ref("t")),
            "body": op("norm", body=call("abandon", transaction=ref("t")))}
        p = packet(u)
        restriction = next(n for n in p["nodes"] if n.get("name") == "in_progress")
        self.assertIn("/restriction", restriction["path"])
        self.assertIn("t", restriction["environment"])
        self.assertNotIn("effects", p)

    def test_paths_escape_role_names(self):
        u = make_unit()
        u["requirement"]["body"]["args"]["body"]["args"] = {"a/b~c": ref("t")}
        p = packet(u)
        r = next(n for n in p["nodes"] if n["kind"] == "ref")
        self.assertTrue(r["path"].endswith("/a~1b~0c"))
        self.assertEqual(expression(p, r["id"]), ref("t"))


class CompactInputTests(unittest.TestCase):
    def assert_lossless(self, p):
        before = copy.deepcopy(p)
        view = compact_input(p)
        self.assertEqual(p, before)
        self.assertEqual(view["sources"], p["sources"])
        ids, declarations, binding_ids = [], {}, []

        def restore(value):
            if isinstance(value, list):
                return [restore(x) for x in value]
            if not isinstance(value, dict):
                return value
            decorations = set()
            if isinstance(value.get("kind"), str):
                ids.append(value["node_id"])
                decorations = {"node_id", "binding_ids", "declaration"}
                if "binding_ids" in value:
                    binding_ids.extend(value["binding_ids"].values())
                if value["kind"] == "ref":
                    declarations[value["node_id"]] = value["declaration"]
            return {k: restore(v) for k, v in value.items() if k not in decorations}

        restored = restore(view["units"])
        self.assertEqual(restored, p["units"])
        self.assertCountEqual(ids, [n["id"] for n in p["nodes"]])
        self.assertCountEqual(binding_ids, [b["id"] for b in p["bindings"]])
        self.assertEqual(declarations, {n["id"]: n["declaration"] for n in p["nodes"] if n["kind"] == "ref"})
        return view

    def test_reviewed_fixture_trees_evidence_and_source_handles_are_lossless(self):
        p = load_structured(ROOT / "tests/fixtures/s2/rfc9250-reviewed-stability-2.json",
                            graph_path=ROOT / "tests/fixtures/document-graphs/rfc9250-depth1.json")
        view = self.assert_lossless(p)
        self.assertLess(len(json.dumps(view)), len(json.dumps(p)))
        self.assertNotIn("nodes", view)
        self.assertNotIn("bindings", view)

    def test_shadowing_escaped_roles_and_action_arguments_remain_distinct(self):
        u = make_unit()
        u["requirement"]["body"] = op("norm", body=op("all", items=[
            call("queue", **{"a/b~c": ref("t"), "node_id": ref("t")}),
            {"kind": "quantify", "quantifier": "forall",
             "variable": {"name": "t", "concept": "transaction"},
             "restriction": call("active", transaction=ref("t")),
             "body": call("reset", purpose=call("abandoned", transaction=ref("t")))}]))
        view = self.assert_lossless(packet(u))
        tree = view["units"][0]["requirement"]
        inner = tree["body"]["args"]["body"]["args"]["items"][1]
        self.assertNotEqual(tree["binding_ids"]["t"], inner["binding_ids"]["t"])
        self.assertEqual(inner["restriction"]["args"]["transaction"]["declaration"], inner["binding_ids"]["t"])


class AcceptanceTests(unittest.TestCase):
    def test_temporal_gate_cannot_be_relabeled_as_positive_duty(self):
        u = make_unit()
        u["requirement"]["body"] = op("norm", body=op(
            "only_after", body=call("process", transaction=ref("t")),
            event=call("handshake", transaction=ref("t"))))
        p = packet(u)
        r = output(p)
        calls = [n["id"] for n in p["nodes"] if n["kind"] == "call"]
        r["links"] = [{"id": "wrong", "kind": "requires_later", "participants": calls,
            "status": "supported", "scope": "selected branch", "meaning": "Only a prerequisite",
            "evidence": [{"source_id": "b", "quote": "The transaction MUST be abandoned."}]}]
        with self.assertRaisesRegex(ValueError, "prerequisite"):
            validate_composition(r, p)
        r["links"][0]["kind"] = "precedes"
        validate_composition(r, p)

    def test_invalid_proposal_gets_bounded_source_based_repair(self):
        p = packet()
        bad = output(p)
        bad["annotations"] = []
        backend = FakeBackend([bad, output(p)])
        trace = []
        compose_structured(p, backend, strategy="direct", trace=trace, max_repairs=1)
        self.assertEqual([r["status"] for r in trace], ["invalid", "validated"])
        feedback = json.loads(backend.requests[1][1].content)
        self.assertEqual(feedback["repair_request"]["candidate"], bad)
        self.assertEqual(feedback["original_input"]["input"], compact_input(p))
        with self.assertRaises(ValueError):
            compose_structured(p, FakeBackend([bad]), strategy="direct", trace=[], max_repairs=0)

    def test_direct_and_relation_first_do_not_claim_readiness(self):
        p = packet()
        for strategy, responses in (("direct", [output(p)]),
                ("relations_first", [{"links": [], "unresolved": []}, output(p)])):
            trace = []
            backend = FakeBackend(responses)
            result = compose_structured(p, backend, strategy=strategy, trace=trace)
            self.assertFalse(result["transition_ready"])
            self.assertEqual(len(trace), len(responses))
            self.assertTrue(all(t["status"] == "validated" for t in trace))
            self.assertEqual(len(result["inherited_contexts"]), len(p["nodes"]))
            for record, request in zip(trace, backend.requests):
                sent = json.loads(request[1].content)
                view = sent if record["stage"] == "structured_relations" else sent["input"]
                self.assertEqual(view, compact_input(p))
                self.assertEqual(record["input_size"]["characters"], len(request[1].content))
                self.assertEqual(record["request_sha256"], hashlib.sha256(
                    (request[0].content + "\n" + request[1].content).encode()).hexdigest())

    def test_model_cannot_add_readiness_or_rewrite_scope(self):
        p = packet()
        for key in ("transition_ready", "requirements"):
            r = output(p)
            r[key] = True
            with self.assertRaises(ValueError):
                validate_composition(r, p)

    def test_nested_purpose_is_not_an_independent_operation(self):
        u = make_unit()
        u["requirement"]["body"]["args"]["body"] = call(
            "reset", purpose=call("indicate", content=call("abandoned", transaction=ref("t"))))
        p = packet(u)
        r = output(p)
        r["behaviors"][0]["operation"] = next(n["id"] for n in p["nodes"] if n.get("name") == "indicate")
        with self.assertRaisesRegex(ValueError, "normative body"):
            validate_composition(r, p)

    def test_condition_and_temporal_observation_are_not_steps(self):
        for wrapper, role in (("when", "condition"), ("requires", "condition"), ("only_after", "event")):
            u = make_unit()
            u["requirement"]["body"] = op("norm", body=op(
                wrapper, body=call("process", transaction=ref("t")),
                **{role: call("observed", transaction=ref("t"))}))
            p = packet(u)
            r = output(p)
            r["behaviors"][0]["operation"] = next(n["id"] for n in p["nodes"] if n.get("name") == "observed")
            with self.assertRaisesRegex(ValueError, "condition or observation"):
                validate_composition(r, p)

    def test_missing_call_or_root_coverage_is_rejected(self):
        p = packet()
        for field in ("annotations", "coverage"):
            r = output(p)
            r[field] = []
            with self.assertRaises(ValueError):
                validate_composition(r, p)

    def test_supported_link_needs_exact_source_evidence(self):
        p = packet()
        r = output(p)
        r["links"] = [{"id": "r", "kind": "corresponds",
            "participants": [p["bindings"][0]["id"], p["nodes"][0]["id"]],
            "status": "supported", "scope": "conditional", "meaning": "proposal", "evidence": []}]
        with self.assertRaises(ValueError):
            validate_composition(r, p)
        r["links"][0]["evidence"] = [{"source_id": "b", "quote": "Invented evidence."}]
        with self.assertRaises(ValueError):
            validate_composition(r, p)

    def test_echoed_credential_is_not_recorded(self):
        backend = FakeBackend(["synthetic-secret-for-test"])
        backend._api_key = "synthetic-secret-for-test"
        trace = []
        with self.assertRaisesRegex(ValueError, "credential"):
            compose_structured(packet(), backend, trace=trace)
        self.assertNotIn(backend._api_key, json.dumps(trace))


class InputTests(unittest.TestCase):
    def write_fixture(self, directory):
        graph = directory / "graph.json"
        graph.write_text(json.dumps({"blocks": [{"id": "b", "text": "The transaction MUST be abandoned."}]}))
        unit = make_unit()
        run = {"anchor_id": "a", "repeat": 1, "status": "accepted", "attempts": [{
            "extraction": {"semantic_units": [unit]}, "review": {"decision": "pass", "issues": []},
            "extraction_trace": [], "review_trace": []}]}
        data = {"stage": "S2", "schema_version": 2, "representation": "structured_requirement_reviewed",
                "source_graph": str(graph), "source_graph_sha256": hashlib.sha256(graph.read_bytes()).hexdigest(),
                "schema_sha256": hashlib.sha256(json.dumps(STRUCTURED_OUTPUT_SCHEMA, sort_keys=True).encode()).hexdigest(),
                "repeat": 1, "semantic_units": [unit], "anchor_runs": [run]}
        artifact = directory / "s2.json"
        artifact.write_text(json.dumps(data))
        return artifact, graph, data

    def test_prepare_does_not_need_credentials_and_does_not_overwrite(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            artifact, _, _ = self.write_fixture(folder)
            target = folder / "s3.json"
            args = [str(artifact), "--prepare-only", "--output", str(target)]
            self.assertEqual(propose_relations.main(args), 0)
            before = target.read_bytes()
            self.assertEqual(propose_relations.main(args), 1)
            self.assertEqual(target.read_bytes(), before)

    def test_graph_relocation_requires_exact_snapshot(self):
        with tempfile.TemporaryDirectory() as temp:
            artifact, graph, _ = self.write_fixture(Path(temp))
            self.assertEqual(len(load_structured(artifact)["units"]), 1)
            graph.write_text(graph.read_text() + " ")
            with self.assertRaisesRegex(ValueError, "graph hash"):
                load_structured(artifact)

    def test_export_cannot_be_changed_after_review(self):
        with tempfile.TemporaryDirectory() as temp:
            artifact, _, data = self.write_fixture(Path(temp))
            data = copy.deepcopy(data)
            data["semantic_units"] = copy.deepcopy(data["semantic_units"])
            data["semantic_units"][0]["provenance"]["normative_keyword"] = "MAY"
            artifact.write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError, "export differs"):
                load_structured(artifact)

    def test_uncited_graph_block_is_not_treated_as_supplied_evidence(self):
        with tempfile.TemporaryDirectory() as temp:
            artifact, graph, data = self.write_fixture(Path(temp))
            graph.write_text(json.dumps({"blocks": [
                {"id": "b", "text": "The transaction MUST be abandoned."},
                {"id": "unread", "text": "Extra definition."}]}))
            data["source_graph_sha256"] = hashlib.sha256(graph.read_bytes()).hexdigest()
            # Both export and reviewed record refer to the same synthetic unit.
            data["semantic_units"][0]["evidence"].append(
                {"path": "/requirement", "source_id": "unread", "quote": "Extra definition."})
            artifact.write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError, "supplied source"):
                load_structured(artifact)


if __name__ == "__main__":
    unittest.main()
