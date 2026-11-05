"""新 S2 表示的离线契约测试：不读配置、实验产物，不访问网络。

真实规范片段用于检查能否表示和查询相关结构；手工构造不是标准答案数据集，
也不用于宣称提取准确率。另用小型人工语句隔离作用域、路径和失败边界。
"""

from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
_TEST_ROOT = _Path(__file__).resolve().parents[2]
for _folder in ("src", "src/requirement-extraction", "src/retrieval", "src/rfc-preprocessor", "src/s3", "src/formal-synthesis", "scripts"):
    _sys.path.insert(0, str(_TEST_ROOT / _folder))


import copy
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).parent))

from structured_requirement import (
    ISSUE_KINDS,
    OPERATOR_ARGUMENTS,
    STRUCTURED_OUTPUT_SCHEMA,
    parse_structured_output,
    resolve_requirement_path,
    used_context_ids,
    validate_candidate,
    validate_requirement,
)


def ref(name):
    return {"kind": "ref", "name": name}


def value(item):
    return {"kind": "value", "value": item}


def field(owner, name):
    return {"kind": "field", "owner": owner, "name": name}


def call(name, **args):
    return {"kind": "call", "name": name, "args": args}


def op(name, **args):
    return {"kind": "op", "name": name, "args": args}


def norm(body):
    return op("norm", body=body)


def scope(bindings, body, context=None):
    return {"kind": "scope", "bindings": bindings, "context": context or [], "body": body}


def quantify(name, concept, body, restriction=None, quantifier="forall"):
    return {"kind": "quantify", "quantifier": quantifier,
            "variable": {"name": name, "concept": concept},
            "restriction": restriction, "body": body}


def candidate(requirement, text="The client MUST send the query.", source_id="RFC1:b"):
    return {"requirement": requirement,
            "evidence": [{"path": "/requirement", "source_id": source_id, "quote": text}],
            "issues": []}


def simple_requirement():
    return scope({"c": "client", "q": "query"},
                 norm(call("send", agent=ref("c"), message=ref("q"))))


def roundtrip(row, sources=None):
    sources = sources if sources is not None else {"RFC1:b": "The client MUST send the query."}
    return parse_structured_output(json.dumps({"semantic_units": [row]}), sources=sources)


class RepresentationExamples(unittest.TestCase):
    def test_owned_id_and_applicability_are_queryable(self):
        source = ("When sending queries over a QUIC connection, "
                  "the DNS Message ID MUST be set to 0.")
        setting = call("set", target=field(ref("q"), "ID"), value=value(0))
        requirement = scope({"q": "DNS query", "c": "QUIC connection"},
                            op("when", condition=call("send", message=ref("q"),
                                                     connection=ref("c")), body=norm(setting)))
        row = candidate(requirement, source, "RFC9250:section-4.2.1-1")
        roundtrip(row, {"RFC9250:section-4.2.1-1": source})
        # 下游可以直接取得属性归属、数值和条件，无须再解析一整句 atom.text。
        base = "/requirement/body/args/body/args/body/args"
        self.assertEqual(resolve_requirement_path(row, base + "/target/owner"), ref("q"))
        self.assertEqual(resolve_requirement_path(row, base + "/value/value"), 0)
        self.assertEqual(resolve_requirement_path(
            row, "/requirement/body/args/condition/name"), "send")

    def test_all_transactions_keep_identity_and_quantifier_restriction(self):
        source = ("If a connection fails, all the in-progress transactions "
                  "on that connection MUST be abandoned.")
        restriction = op("all", items=[
            call("in_progress", transaction=ref("t")),
            call("on_connection", transaction=ref("t"), connection=ref("c")),
        ])
        quantified = quantify("t", "DNS transaction", call("abandon", transaction=ref("t")),
                              restriction=restriction)
        row = candidate(scope({"c": "connection"}, op(
            "when", condition=call("fail", connection=ref("c")), body=norm(quantified))), source)
        roundtrip(row, {"RFC1:b": source})
        path = "/requirement/body/args/body/args/body"
        self.assertEqual(resolve_requirement_path(row, path + "/quantifier"), "forall")
        self.assertEqual(resolve_requirement_path(
            row, path + "/restriction/args/items/1/args/connection"), ref("c"))
        # 原文未唯一指定执行者时不补造 agent，更不推导 delete/update 效果。
        self.assertEqual(resolve_requirement_path(row, path + "/body/args"), {"transaction": ref("t")})

    def test_capability_and_consideration_remain_nested(self):
        capability = call("be_able", agent=ref("s"), content=call(
            "handle", request_type=value("IXFR"), number=value("multiple"),
            manner=value("concurrently"), connection=ref("c")))
        consideration = call("consider", agent=ref("s"), content=call(
            "configure", server=ref("c"), mechanism=value("Address Validation using Retry")))
        for content, text in [
            (capability, "DoQ servers MUST be able to handle multiple concurrent IXFR "
                         "requests on a single QUIC connection."),
            (consideration, "DoQ implementations SHOULD consider configuring servers to use "
                            "the Address Validation using Retry Packets procedure defined in RFC9000."),
        ]:
            with self.subTest(predicate=content["name"]):
                row = candidate(scope({"s": "implementation", "c": "protocol object"},
                                      norm(content)), text)
                self.assertEqual(roundtrip(row, {"RFC1:b": text})["semantic_units"][0], row)
                self.assertIn("content", resolve_requirement_path(row, "/requirement/body/args/body/args"))

    def test_necessary_condition_is_not_rewritten_to_when(self):
        use = call("use", agent=ref("c"), token=ref("t"))
        condition = call("use_session_resumption", agent=ref("c"))
        prerequisite = scope({"c": "client", "t": "address validation token"},
                             norm(op("requires", body=use, condition=condition)))
        applicable = scope({"c": "client", "t": "address validation token"},
                           op("when", condition=condition, body=norm(use)))
        for tree in (prerequisite, applicable):
            self.assertEqual(validate_requirement(tree), {})
        self.assertNotEqual(prerequisite, applicable)

    def test_shared_modality_and_three_temporal_forms_are_preserved(self):
        bindings = {"a": "first event", "b": "second event"}
        for relation in [
            op("before", first=ref("a"), second=ref("b")),
            op("only_after", body=ref("b"), event=ref("a")),
            op("sequence", items=[call("perform", event=ref("a")), call("perform", event=ref("b"))]),
        ]:
            with self.subTest(relation=relation["name"]):
                tree = scope(bindings, norm(op("any", items=[
                    relation, call("abandon", event=ref("b")),
                ])))
                row = candidate(tree)
                self.assertEqual(roundtrip(row)["semantic_units"][0]["requirement"], tree)
        # 此检查只证明结构不被改写，不证明 before/only_after/sequence 相互等价。

    def test_background_definition_does_not_become_an_obligation(self):
        definition = call("defined_as", term=call("replayable", transaction=ref("t")),
                          definition=op("any", items=[
                              call("equal", left=field(ref("t"), "OPCODE"), right=value("QUERY")),
                              call("equal", left=field(ref("t"), "OPCODE"), right=value("NOTIFY")),
                          ]))
        tree = scope({"t": "transaction"}, norm(call("protect", transaction=ref("t"))),
                     context=[definition])
        self.assertEqual(validate_requirement(tree), {})
        self.assertEqual(tree["context"][0], definition)

    def test_dot_matching_keeps_two_owners(self):
        # 引用匹配是一个关系，不在 S2 把它改成某个对象的赋值。
        tree = scope({"q": "DNS query", "r": "DNS response"}, norm(call(
            "match", left=field(ref("q"), "ID"), right=field(ref("r"), "ID"))))
        self.assertEqual(validate_requirement(tree), {})
        args = tree["body"]["args"]["body"]["args"]
        self.assertNotEqual(args["left"]["owner"], args["right"]["owner"])

    def test_doh_nested_comparison_without_protocol_specific_nodes(self):
        text = ("freshness lifetime of a DoH HTTP response MUST be less than or equal "
                "to the smallest TTL")
        minimum = call("minimum_attribute", collection=field(ref("dns"), "Answer"),
                       attribute=value("TTL"))
        tree = scope({"http": "HTTP response", "dns": "DNS response"}, norm(call(
            "less_equal", left=field(ref("http"), "freshness_lifetime"), right=minimum)))
        row = candidate(tree, text, "RFC8484:section-5.1:excerpt")
        roundtrip(row, {"RFC8484:section-5.1:excerpt": text})
        self.assertEqual(resolve_requirement_path(
            row, "/requirement/body/args/body/args/right/args/collection/owner"), ref("dns"))

    def test_data_layout_is_not_a_temporal_sequence(self):
        layout = call("ordered_layout", parts=[
            call("length_field", width=call("quantity", number=value(2), unit=value("octet"))),
            field(ref("q"), "content"),
        ])
        tree = scope({"q": "DNS message"}, norm(call("encode", message=ref("q"), layout=layout)))
        self.assertEqual(validate_requirement(tree), {})
        self.assertEqual(len(layout["args"]["parts"]), 2)

    def test_existential_scope_and_empty_data_collection(self):
        tree = norm(quantify("q", "query", call("retain", query=ref("q")), quantifier="exists"))
        self.assertEqual(validate_requirement(tree), {})
        # 空集合是一个数据值；不等于允许 all/any/sequence 没有子项。
        self.assertEqual(validate_requirement(norm(call("empty_set", elements=[]))), {})

    def test_single_positive_content_is_not_duplicated_or_negated(self):
        # 原始 MUST NOT 等关键词不由模型填写；该模块不据此把正向内容再次取反。
        row = candidate(scope({"c": "DoQ connection"},
                              norm(call("use_port", connection=ref("c"), port=value(53)))))
        before = copy.deepcopy(row)
        self.assertEqual(roundtrip(row)["semantic_units"][0], before)
        self.assertEqual(row, before)


class StructuralRejections(unittest.TestCase):
    def assert_invalid(self, node):
        with self.assertRaises(ValueError):
            validate_requirement(node)

    def test_unbound_reference_and_shadowing(self):
        for tree in [
            norm(call("send", message=ref("q"))),
            scope({"q": "query"}, norm(scope({"q": "response"}, call("send", message=ref("q"))))),
            scope({"q": "query"}, norm(quantify("q", "response", call("send", message=ref("q"))))),
        ]:
            with self.subTest(tree=tree):
                self.assert_invalid(tree)

    def test_branch_and_quantifier_bindings_do_not_leak(self):
        isolated = [
            scope({"q": "query"}, call("send", message=ref("q"))),
            quantify("q", "query", call("send", message=ref("q"))),
        ]
        for first in isolated:
            with self.subTest(kind=first["kind"]):
                self.assert_invalid(norm(op("all", items=[first, call("send", message=ref("q"))])))
        # 无遮蔽不等于全局禁止重名：互不相交的两个作用域可以各自声明 q。
        self.assertEqual(validate_requirement(norm(op("any", items=isolated))), {})

    def test_norm_cannot_be_missing_nested_or_split(self):
        a = call("act")
        for tree in [
            a, norm(norm(a)), op("any", items=[norm(a), norm(a)]),
            op("all", items=[norm(a), a]), norm(call("ability", content=norm(a))),
            op("when", condition=norm(a), body=a),
            scope({"q": "query"}, norm(a), context=[norm(a)]),
            quantify("q", "query", norm(a), restriction=norm(a)),
        ]:
            with self.subTest(tree=tree):
                self.assert_invalid(tree)

    def test_unknown_kinds_fields_names_and_wrong_arity(self):
        for tree in [
            {"kind": "atom", "text": "send"},
            {"kind": "unknown"}, {"kind": ["call"]},
            {"kind": "op", "name": [], "args": {}},
            norm(op("update_state", target=value("closed"))),
            norm(op("requires", body=call("process"))),
            norm(op("not", body=call("process"), condition=call("ready"))),
            norm({"kind": "call", "name": "send", "args": {}, "subject": "client"}),
            norm(call("when", condition=call("ready"), body=call("send"))),
            norm(call("send", message="a complete sentence instead of an expression")),
            norm({"kind": "call", "name": "send", "args": []}),
            scope({}, norm(call("send"))),
            scope({"q": " "}, norm(call("send"))),
            scope({"q": "query"}, norm(call("send")), context="not a list"),
            quantify("q", "query", norm(call("send")), quantifier="most"),
        ]:
            with self.subTest(tree=tree):
                self.assert_invalid(tree)

    def test_group_requires_two_children(self):
        for name in ("all", "any", "sequence"):
            for items in ([], [call("send")], None, "text"):
                with self.subTest(operator=name, items=items):
                    self.assert_invalid(norm(op(name, items=items)))

    def test_finite_scalars_and_no_null_placeholder(self):
        for item in (None, {}, [], float("nan"), float("inf"), float("-inf")):
            with self.subTest(value=item):
                self.assert_invalid(norm(call("equal", right=value(item))))
        for item in ("", "853", 853, -1, 0.5, True, False):
            self.assertEqual(validate_requirement(norm(call("equal", right=value(item)))), {})

    def test_binding_restriction_and_field_shapes(self):
        for tree in [
            norm({"kind": "field", "name": "ID"}),
            norm(field(norm(call("send")), "ID")),
            norm(field(value(0), "")),
            scope({"q": "query"}, norm(quantify("t", "transaction", call("send"),
                                               restriction=ref("outside")))),
            norm({"kind": "ref", "name": []}),
            scope({1: "query"}, norm(call("send"))),
        ]:
            with self.subTest(tree=tree):
                self.assert_invalid(tree)


class EvidenceAndParsing(unittest.TestCase):
    def setUp(self):
        self.sources = {"RFC1:b": "The client MUST send the query.",
                        "RFC1:c": "The stream belongs to the connection."}
        self.row = candidate(simple_requirement())

    def test_json_pointer_escape_and_direct_queries(self):
        tree = norm(call("record", **{"a/b~c": [value(1), value(2)], "~1": value(3)}))
        row = candidate(tree)
        self.assertEqual(resolve_requirement_path(row, "/requirement/args/body/args/a~1b~0c/1/value"), 2)
        self.assertEqual(resolve_requirement_path(row, "/requirement/args/body/args/~01/value"), 3)
        for path in [
            "", "#/requirement", "/provenance", "/evidence/0", "/requirementX",
            "/requirement/missing", "/requirement/args/body/args/a~1b~0c/-1",
            "/requirement/args/body/args/a~1b~0c/01",
            "/requirement/args/body/args/a~1b~0c/2",
            "/requirement/args/body/args/a~1b~0c/-",
            "/requirement/args/body/args/a~2b", "/requirement/args/body/args/a~",
        ]:
            with self.subTest(path=path), self.assertRaises(ValueError):
                resolve_requirement_path(row, path)

    def test_source_quote_allows_whitespace_but_not_rewriting(self):
        self.row["evidence"][0]["quote"] = "The client\nMUST send the query."
        validate_candidate(self.row, sources=self.sources)
        for quote in ("The server MUST send the query.", "The client ... the query.", " "):
            with self.subTest(quote=quote), self.assertRaises(ValueError):
                row = copy.deepcopy(self.row)
                row["evidence"][0]["quote"] = quote
                validate_candidate(row, sources=self.sources)

    def test_quote_must_come_from_the_cited_available_block(self):
        for source_id in ("RFC1:not_retrieved", "RFC1:c"):
            with self.subTest(source_id=source_id), self.assertRaises(ValueError):
                row = copy.deepcopy(self.row)
                row["evidence"][0]["source_id"] = source_id
                validate_candidate(row, sources=self.sources)

    def test_required_evidence_and_exact_report_fields(self):
        mutations = [
            lambda x: x.update(evidence=[]),
            lambda x: x.update(evidence={}),
            lambda x: x["evidence"][0].update(path="/issues"),
            lambda x: x["evidence"][0].update(quote=""),
            lambda x: x["evidence"][0].update(source_id=[]),
            lambda x: x["evidence"][0].update(confidence=1),
            lambda x: x.update(issues={}),
            lambda x: x.update(provenance={"normative_keyword": "MUST"}),
        ]
        for mutate in mutations:
            with self.subTest(mutation=mutate), self.assertRaises(ValueError):
                row = copy.deepcopy(self.row)
                mutate(row)
                validate_candidate(row, sources=self.sources)

    def test_issue_kinds_are_preserved_not_turned_into_pass(self):
        for kind in ISSUE_KINDS:
            with self.subTest(kind=kind):
                row = copy.deepcopy(self.row)
                row["issues"] = [{"path": "/requirement", "kind": kind,
                                  "detail": "This is unresolved, not an extraction success claim."}]
                self.assertEqual(roundtrip(row, self.sources)["semantic_units"][0]["issues"], row["issues"])
        for bad in [
            {"path": "/requirement", "kind": "extraction_error", "detail": "retry needed"},
            {"path": "/missing", "kind": "context_missing", "detail": "missing"},
            {"path": "/requirement", "kind": "context_missing", "detail": " "},
        ]:
            with self.subTest(issue=bad), self.assertRaises(ValueError):
                row = copy.deepcopy(self.row)
                row["issues"] = [bad]
                validate_candidate(row, sources=self.sources)

    def test_opaque_requires_local_issue_and_covering_original_text(self):
        text = "The peer MAY act in some cases."
        row = candidate(norm({"kind": "opaque", "text": "in some cases"}), text)
        path = "/requirement/args/body"
        row["issues"] = [{"path": path, "kind": "source_ambiguity",
                          "detail": "The source does not identify the cases."}]
        for citation_path in ("/requirement", path, path + "/text"):
            with self.subTest(citation_path=citation_path):
                row["evidence"][0]["path"] = citation_path
                validate_candidate(row, sources={"RFC1:b": text})
        for mutation in (
            lambda x: x.update(issues=[]),
            lambda x: x["issues"][0].update(path="/requirement"),
            lambda x: x["evidence"][0].update(path="/requirement/args/body/kind"),
            lambda x: x["evidence"][0].update(quote="The peer MAY"),
            lambda x: x["requirement"]["args"]["body"].update(text="in all cases"),
        ):
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                bad = copy.deepcopy(row)
                mutation(bad)
                validate_candidate(bad, sources={"RFC1:b": text})

    def test_each_opaque_must_be_reported_even_inside_a_call(self):
        text = "unknown first condition; unknown second condition"
        first = {"kind": "opaque", "text": "unknown first condition"}
        second = {"kind": "opaque", "text": "unknown second condition"}
        row = candidate(norm(call("relate", parts=[first, second])), text)
        paths = validate_requirement(row["requirement"])
        self.assertEqual(len(paths), 2)
        row["issues"] = [{"path": path, "kind": "representation_gap", "detail": "Unsupported relation."}
                         for path in paths]
        validate_candidate(row, sources={"RFC1:b": text})
        row["issues"].pop()
        with self.assertRaises(ValueError):
            validate_candidate(row, sources={"RFC1:b": text})

    def test_context_ids_are_derived_not_confused_with_retrieval_log(self):
        self.row["evidence"].append({"path": "/requirement", "source_id": "RFC1:c",
                                     "quote": self.sources["RFC1:c"]})
        self.row["evidence"].append(copy.deepcopy(self.row["evidence"][-1]))
        validate_candidate(self.row, sources={**self.sources, "RFC1:unused": "Retrieved but not cited."})
        self.assertEqual(used_context_ids(self.row, source_block_id="RFC1:b"), ["RFC1:c"])

    def test_parser_rejects_duplicate_keys_invalid_json_and_overflow(self):
        valid = json.dumps({"semantic_units": [self.row]})
        for content in [
            '{"semantic_units":[],"semantic_units":[]}',
            valid.replace('"name": "send"', '"name": "send", "name": "receive"'),
            "```json\n" + valid + "\n```", "null", "[]", "", '{"semantic_units":null}',
            '{"semantic_units":[],"extra":true}', '{"semantic_units":NaN}',
            '{"semantic_units":Infinity}',
        ]:
            with self.subTest(content=content), self.assertRaises(ValueError):
                parse_structured_output(content, sources=self.sources)
        row = candidate(norm(call("number", number=value(0))))
        overflowing = json.dumps({"semantic_units": [row]}).replace('"value": 0', '"value": 1e999')
        with self.assertRaises(ValueError):
            parse_structured_output(overflowing, sources=self.sources)

    def test_empty_output_and_multiple_units_use_unit_relative_paths(self):
        self.assertEqual(parse_structured_output('{"semantic_units":[]}', sources={}), {"semantic_units": []})
        payload = {"semantic_units": [self.row, copy.deepcopy(self.row)]}
        self.assertEqual(parse_structured_output(json.dumps(payload), sources=self.sources), payload)
        payload["semantic_units"][1]["evidence"][0]["path"] = "/semantic_units/1/requirement"
        with self.assertRaisesRegex(ValueError, "semantic_units/1"):
            parse_structured_output(json.dumps(payload), sources=self.sources)

    def test_schema_is_self_contained_and_signatures_are_shared(self):
        schema = json.loads(json.dumps(STRUCTURED_OUTPUT_SCHEMA))
        self.assertEqual(len(OPERATOR_ARGUMENTS), 9)
        variants = schema["$defs"]["expression"]["anyOf"]
        self.assertEqual({x["properties"]["kind"]["const"] for x in variants},
                         {"ref", "value", "field", "call", "op", "scope", "quantify", "opaque"})
        for node in variants:
            if node["properties"]["kind"]["const"] == "op":
                name = node["properties"]["name"]["const"]
                self.assertEqual(set(node["properties"]["args"]["required"]),
                                 set(OPERATOR_ARGUMENTS[name]))
        self.assertEqual(set(schema["properties"]["semantic_units"]["items"]["required"]),
                         {"requirement", "evidence", "issues"})

    def test_structural_validation_does_not_claim_semantic_fidelity(self):
        # 引文真实且形状合法，并不证明“send”应该被解读为“delete”。
        # 显式保护这个边界，防止将格式测试的通过率包装为语义正确率。
        self.row["requirement"]["body"]["args"]["body"]["name"] = "delete"
        validate_candidate(self.row, sources=self.sources)
        self.assertNotIn("decision", self.row)


if __name__ == "__main__":
    unittest.main()
