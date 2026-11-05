"""Validate review reports, source quotations and candidate paths."""
import re
from json_output import _object, _keys, _text, read_json

_TEXT = {"type": "string"}
REVIEW_SCHEMA = _object({
    "decision": {"type": "string", "enum": ["pass", "revise", "unresolved"]},
    "issues": {"type": "array", "items": _object({
        "target_path": _TEXT,
        "evidence": {"type": "array", "minItems": 1, "items": _object({
            "source_id": _TEXT, "quote": _TEXT,
        })},
        "problem": _TEXT,
    })},
})

def _resolve_path(candidate: dict, path: str) -> None:
    """仅接受指向本次候选内容的 JSON Pointer；遗漏项指向其已有父节点。

数组索引相对于当前 anchor 的 semantic_units，不能拿输入文件的全局索引
定位。程序负责的 provenance 不属于模型可建议修改的内容。
"""
    if not isinstance(path, str) or not re.fullmatch(
        r"/semantic_units(?:/(?:0|[1-9][0-9]*)/(?:requirement|semantic_review)(?:/.*)?)?", path
    ):
        raise ValueError("issue target_path must locate candidate semantic content")
    value = candidate
    for token in path.split("/")[1:]:
        if re.search(r"~(?![01])", token):
            raise ValueError("invalid JSON Pointer escape")
        token = token.replace("~1", "/").replace("~0", "~")
        if isinstance(value, dict) and token in value:
            value = value[token]
        elif isinstance(value, list) and re.fullmatch(r"0|[1-9][0-9]*", token) and int(token) < len(value):
            value = value[int(token)]
        else:
            raise ValueError("issue target_path does not exist in candidate")

def parse_review_output(content: str, *, candidate: dict, evidence: dict) -> dict:
    """拒绝伪造引用、无效路径及互相矛盾的报告状态，不判断语义蕴含关系。"""
    report = read_json(content)
    _keys(report, {"decision", "issues"}, "review")
    if report["decision"] not in ("pass", "revise", "unresolved"):
        raise ValueError("invalid review decision")
    issues = report["issues"]
    if not isinstance(issues, list):
        raise ValueError("issues must be a list")
    if (report["decision"] == "pass") != (len(issues) == 0):
        raise ValueError("pass requires no issues; revise/unresolved require issues")
    for issue in issues:
        _keys(issue, {"target_path", "evidence", "problem"}, "issue")
        _resolve_path(candidate, issue["target_path"])
        _text(issue["problem"], "issue/problem")
        if not isinstance(issue["evidence"], list) or not issue["evidence"]:
            raise ValueError("each issue requires source evidence")
        for citation in issue["evidence"]:
            _keys(citation, {"source_id", "quote"}, "citation")
            _text(citation["source_id"], "citation/source_id")
            _text(citation["quote"], "citation/quote")
            block = evidence.get(citation["source_id"])
            # 仅忽略换行、缩进差异；省略号、改写或拼接片段不能冒充原文。
            if block is None or " ".join(citation["quote"].split()) not in " ".join(block["text"].split()):
                raise ValueError("citation must quote a supplied or retrieved source block")
    return report
