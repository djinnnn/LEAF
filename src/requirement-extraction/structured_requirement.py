"""S2 要求树的 JSON Schema 和程序校验规则。

模型只输出 requirement、evidence、issues；SemanticUnit ID 和 provenance
由提取器在校验后组装。

JSON Schema 描述 JSON 形状；本地检查补充作用域、规范标记、证据和缺口约束。
Schema 合法不等于原义正确：词义、论元角色、引证是否充分，以及条件方向等，
仍须语义复核。动态论元名使用标准 JSON Schema，不承诺特定后端的 strict
response format 支持。
"""

from __future__ import annotations

from collections.abc import Mapping
import math
import re

from json_output import _keys, _object, _text, read_json


_TEXT = {"type": "string", "pattern": r"\S"}
_EXPR = {"$ref": "#/$defs/expression"}
_EXPRESSIONS = {"type": "array", "items": _EXPR}
_GROUP = {"type": "array", "items": _EXPR, "minItems": 2}
_PATH = {"type": "string", "pattern": r"^/requirement(/|$)"}
ISSUE_KINDS = ("context_missing", "source_ambiguity", "representation_gap")

# 与校验器共享参数表，避免 Schema 和本地检查各维护一套运算符签名。
# norm 仅标记位置，规范词读取程序保存的 provenance，不在树内再次存储。
OPERATOR_ARGUMENTS = {
    "norm": {"body": _EXPR},
    "all": {"items": _GROUP},
    "any": {"items": _GROUP},
    "not": {"body": _EXPR},
    "when": {"condition": _EXPR, "body": _EXPR},
    "requires": {"body": _EXPR, "condition": _EXPR},
    "sequence": {"items": _GROUP},
    "before": {"first": _EXPR, "second": _EXPR},
    "only_after": {"body": _EXPR, "event": _EXPR},
}


def _node(kind: str, **properties: dict) -> dict:
    """表达式固定字段；词汇表开放不意味着允许任意增加节点字段。"""
    return _object({"kind": {"const": kind}, **properties})


_EXPRESSION = {"anyOf": [
    _node("ref", name=_TEXT),
    _node("value", value={"type": ["string", "number", "boolean"]}),
    _node("field", owner=_EXPR, name=_TEXT),
    _node("call", name=_TEXT, args={
        "type": "object", "propertyNames": _TEXT,
        "additionalProperties": {"anyOf": [_EXPR, _EXPRESSIONS]},
    }),
    *[
        _node("op", name={"const": name}, args=_object(arguments))
        for name, arguments in OPERATOR_ARGUMENTS.items()
    ],
    _node("scope", bindings={
        "type": "object", "minProperties": 1,
        "propertyNames": _TEXT, "additionalProperties": _TEXT,
    }, context=_EXPRESSIONS, body=_EXPR),
    _node("quantify", quantifier={"enum": ["forall", "exists"]},
          variable=_object({"name": _TEXT, "concept": _TEXT}),
          restriction={"anyOf": [_EXPR, {"type": "null"}]}, body=_EXPR),
    _node("opaque", text=_TEXT),
]}

_CANDIDATE = _object({
    "requirement": _EXPR,
    "evidence": {"type": "array", "minItems": 1, "items": _object({
        "path": _PATH, "source_id": _TEXT, "quote": _TEXT,
    })},
    "issues": {"type": "array", "items": _object({
        "path": _PATH, "kind": {"enum": list(ISSUE_KINDS)}, "detail": _TEXT,
    })},
})

STRUCTURED_OUTPUT_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    **_object({"semantic_units": {"type": "array", "items": _CANDIDATE}}),
    "$defs": {"expression": _EXPRESSION},
}


def _child_path(path: str, name: str) -> str:
    """生成 JSON Pointer，不能把论元名中的 / 或 ~ 当作路径分隔符。"""
    return path + "/" + name.replace("~", "~0").replace("/", "~1")


def validate_requirement(requirement: dict) -> dict[str, str]:
    """检查表达式，返回 opaque 的路径到原文片段的映射，不改写输入。

scope 的绑定在其 context 和 body 可见；量化绑定在 restriction 和 body
可见。兄弟节点不能共享新声明的变量，也禁止遮蔽外层变量。

norm 可以由 scope、quantify、when 包围，但必须位于所统辖的组合之外；
不能藏在普通论元、条件、背景定义或组合的某个子项中，也不能嵌套。
条件、词汇函数的返回类型与协议含义尚未规范化，不在这里猜测其类型。
"""
    opaque = {}

    def visit(node, env: frozenset[str], path: str, allow_norm: bool) -> int:
        if not isinstance(node, dict):
            raise ValueError(f"{path}: expected an expression object")
        kind = node.get("kind")
        if kind == "ref":
            _keys(node, {"kind", "name"}, path)
            _text(node["name"], path + "/name")
            if node["name"] not in env:
                raise ValueError(f"{path}: unbound reference {node['name']!r}")
        elif kind == "value":
            _keys(node, {"kind", "value"}, path)
            value = node["value"]
            # null 表示未知的惯例不适用于字面值；未知语义使用 opaque + issue。
            if (type(value) not in (str, int, float, bool)
                    or (type(value) is float and not math.isfinite(value))):
                raise ValueError(f"{path}: expected a finite JSON scalar, not null")
        elif kind == "field":
            _keys(node, {"kind", "owner", "name"}, path)
            _text(node["name"], path + "/name")
            visit(node["owner"], env, path + "/owner", False)
        elif kind == "call":
            _keys(node, {"kind", "name", "args"}, path)
            _text(node["name"], path + "/name")
            if node["name"] in OPERATOR_ARGUMENTS:
                raise ValueError(f"{path}: reserved relationship must use op")
            if not isinstance(node["args"], dict):
                raise ValueError(f"{path}/args: expected named arguments")
            for role, value in node["args"].items():
                _text(role, path + "/args")
                target = _child_path(path + "/args", role)
                # 列表是数据集合，不隐含 all/any/sequence；空数据集合可合法存在。
                if isinstance(value, list):
                    for index, item in enumerate(value):
                        visit(item, env, f"{target}/{index}", False)
                else:
                    visit(value, env, target, False)
        elif kind == "op":
            _keys(node, {"kind", "name", "args"}, path)
            name = node["name"]
            _text(name, path + "/name")
            if name not in OPERATOR_ARGUMENTS:
                raise ValueError(f"{path}: unknown operator {name!r}")
            args = node["args"]
            _keys(args, set(OPERATOR_ARGUMENTS[name]), path + "/args")
            if name == "norm":
                if not allow_norm:
                    raise ValueError(f"{path}: norm is not allowed in this position")
                visit(args["body"], env, path + "/args/body", False)
                return 1
            if name in ("all", "any", "sequence"):
                items = args["items"]
                if not isinstance(items, list) or len(items) < 2:
                    raise ValueError(f"{path}/args/items: expected at least two items")
                for index, item in enumerate(items):
                    visit(item, env, f"{path}/args/items/{index}", False)
            elif name == "when":
                visit(args["condition"], env, path + "/args/condition", False)
                return visit(args["body"], env, path + "/args/body", allow_norm)
            else:
                for role, value in args.items():
                    visit(value, env, _child_path(path + "/args", role), False)
        elif kind == "scope":
            _keys(node, {"kind", "bindings", "context", "body"}, path)
            bindings = node["bindings"]
            if not isinstance(bindings, dict) or not bindings:
                raise ValueError(f"{path}/bindings: expected nonempty bindings")
            for name, concept in bindings.items():
                _text(name, path + "/bindings")
                _text(concept, _child_path(path + "/bindings", name))
            if set(bindings) & env:
                raise ValueError(f"{path}: variable shadowing is not allowed")
            local = env | frozenset(bindings)
            if not isinstance(node["context"], list):
                raise ValueError(f"{path}/context: expected a list")
            for index, fact in enumerate(node["context"]):
                visit(fact, local, f"{path}/context/{index}", False)
            return visit(node["body"], local, path + "/body", allow_norm)
        elif kind == "quantify":
            _keys(node, {"kind", "quantifier", "variable", "restriction", "body"}, path)
            if node["quantifier"] not in ("forall", "exists"):
                raise ValueError(f"{path}: expected forall or exists")
            variable = node["variable"]
            _keys(variable, {"name", "concept"}, path + "/variable")
            _text(variable["name"], path + "/variable/name")
            _text(variable["concept"], path + "/variable/concept")
            if variable["name"] in env:
                raise ValueError(f"{path}: variable shadowing is not allowed")
            local = env | {variable["name"]}
            if node["restriction"] is not None:
                visit(node["restriction"], local, path + "/restriction", False)
            return visit(node["body"], local, path + "/body", allow_norm)
        elif kind == "opaque":
            _keys(node, {"kind", "text"}, path)
            _text(node["text"], path + "/text")
            opaque[path] = node["text"]
        else:
            raise ValueError(f"{path}: unknown expression kind {kind!r}")
        return 0

    if visit(requirement, frozenset(), "/requirement", True) != 1:
        raise ValueError("/requirement: expected exactly one norm marker")
    return opaque


def resolve_requirement_path(candidate: dict, path: str):
    """解析只允许指向 requirement 的 JSON Pointer，不允许引用报告或元数据。

此函数也可供离线测试直接查询 owner、参数和条件。它不重新解析自然语言，
不允许负索引、前导零索引、URI fragment 或错误的 ~ 转义。
"""
    if not isinstance(path, str) or not (
        path == "/requirement" or path.startswith("/requirement/")
    ):
        raise ValueError("path must locate requirement content")
    value = candidate
    for token in path.split("/")[1:]:
        if re.search(r"~(?![01])", token):
            raise ValueError(f"{path}: invalid JSON Pointer escape")
        token = token.replace("~1", "/").replace("~0", "~")
        if isinstance(value, dict) and token in value:
            value = value[token]
        elif (isinstance(value, list) and re.fullmatch(r"0|[1-9][0-9]*", token)
              and int(token) < len(value)):
            value = value[int(token)]
        else:
            raise ValueError(f"{path}: path does not exist")
    return value


def _normalized(text: str) -> str:
    """引用比对只忽略空白，不容忍改写、数字变化或省略拼接。"""
    return " ".join(text.split())


def validate_candidate(candidate: dict, *, sources: Mapping[str, str]) -> None:
    """校验一个模型候选，不读取文件、不补全来源、不生成通过/就绪结论。

sources 仅包含本次实际提供或检索到的 block_id -> 原文，必须由调用方提供；
不能直接用整张图代替它。合法问题记录不会使解析失败，但不代表问题已解决。
模型解析错误应由后续复核要求修正，不伪装成第四种“原文歧义”。
"""
    _keys(candidate, {"requirement", "evidence", "issues"}, "candidate")
    opaque = validate_requirement(candidate["requirement"])
    validate_evidence_and_issues(candidate, sources=sources, opaque=opaque)


def validate_evidence_and_issues(
    candidate: dict, *, sources: Mapping[str, str], opaque: Mapping[str, str],
) -> None:
    """在要求树校验之后，核对来源、路径及 opaque 的证据和缺口关联。"""
    evidence = candidate["evidence"]
    if not isinstance(evidence, list) or not evidence:
        raise ValueError("evidence: expected at least one citation")
    for index, citation in enumerate(evidence):
        path = f"evidence/{index}"
        _keys(citation, {"path", "source_id", "quote"}, path)
        resolve_requirement_path(candidate, citation["path"])
        _text(citation["source_id"], path + "/source_id")
        _text(citation["quote"], path + "/quote")
        source = sources.get(citation["source_id"])
        if not isinstance(source, str) or _normalized(citation["quote"]) not in _normalized(source):
            raise ValueError(f"{path}: quote must occur in a supplied source block")

    issues = candidate["issues"]
    if not isinstance(issues, list):
        raise ValueError("issues: expected a list")
    issue_paths = set()
    for index, issue in enumerate(issues):
        path = f"issues/{index}"
        _keys(issue, {"path", "kind", "detail"}, path)
        resolve_requirement_path(candidate, issue["path"])
        if issue["kind"] not in ISSUE_KINDS:
            raise ValueError(f"{path}: unknown issue kind")
        _text(issue["detail"], path + "/detail")
        issue_paths.add(issue["path"])

    for path, text in opaque.items():
        # 问题必须定位到 opaque 本身，不能用一个笼统的根节点问题遮盖所有缺口。
        if path not in issue_paths:
            raise ValueError(f"{path}: opaque requires an issue at its own path")
        # 父节点的引证可以覆盖子树；也接受直接指向 opaque.text 的引证。
        # 文本必须来自相应摘录，不能把模型解释作为“未解析原文”混入结果。
        if not any(
            (path == item["path"] or path.startswith(item["path"] + "/")
             or item["path"] == path + "/text")
            and _normalized(text) in _normalized(item["quote"])
            for item in evidence
        ):
            raise ValueError(f"{path}: opaque text requires covering source evidence")


def parse_structured_output(content: str, *, sources: Mapping[str, str]) -> dict:
    """解析模型输出并逐个校验候选；路径相对各自 SU，而非整个批次。

沿用原解析器对重复键、NaN/Infinity 和非 JSON 包装的拒绝策略；字面值检查
还会拒绝 1e999 等解码后溢出为无穷的数字。不排序、不展平、不修改输入树。
空列表只表示结构合法，不代表确实没有要求；遗漏仍由语义复核判定。
"""
    _text(content, "content")
    payload = read_json(content)
    _keys(payload, {"semantic_units"}, "$")
    if not isinstance(payload["semantic_units"], list):
        raise ValueError("semantic_units: expected a list")
    for index, candidate in enumerate(payload["semantic_units"]):
        try:
            validate_candidate(candidate, sources=sources)
        except ValueError as error:
            raise ValueError(f"semantic_units/{index}: {error}") from error
    return payload


def used_context_ids(candidate: dict, *, source_block_id: str) -> list[str]:
    """从已校验候选推导实际引证的上下文，不能当作全部工具检索记录。"""
    return sorted({item["source_id"] for item in candidate["evidence"]} - {source_block_id})
