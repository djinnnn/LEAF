"""接收 S2 section 交付，保留完整语义单元及其规范锚点。"""

from pathlib import Path
import sys

_SRC = Path(__file__).resolve().parents[1]
for _directory in (_SRC / "rfc-preprocessor", _SRC / "requirement-extraction"):
    if str(_directory) not in sys.path:
        sys.path.insert(0, str(_directory))

from data_models import BCP14Keyword
from json_output import read_json
from structured_requirement import OPERATOR_ARGUMENTS


def _field(record, key, expected, path):
    value = record.get(key) if isinstance(record, dict) else None
    if type(value) is not expected or (expected is str and not value.strip()):
        raise ValueError(f"{path}/{key}: expected {expected.__name__}")
    return value


def _norms(node, path):
    """生成 (单元内 JSON Pointer, norm 节点)。"""
    if isinstance(node, dict):
        if node.get("kind") == "op" and node.get("name") == "norm":
            yield path, node
        for key, child in node.items():
            token = key.replace("~", "~0").replace("/", "~1")
            yield from _norms(child, f"{path}/{token}")
    elif isinstance(node, list):
        for index, child in enumerate(node):
            yield from _norms(child, f"{path}/{index}")


def _receive_section(run, target, section_id, path):
    anchors = {}
    for index, anchor in enumerate(_field(target, "anchors", list, path + "/target")):
        location = f"{path}/target/anchors/{index}"
        anchor_id = _field(anchor, "id", str, location)
        if anchor_id in anchors:
            raise ValueError(f"{location}/id: duplicate anchor {anchor_id}")
        keyword = _field(anchor, "keyword", str, location)
        try:
            BCP14Keyword(keyword)
        except ValueError:
            raise ValueError(f"{location}/keyword: unknown BCP 14 keyword {keyword!r}") from None
        _field(anchor, "block_id", str, location)
        start = _field(anchor, "start_offset", int, location)
        end = _field(anchor, "end_offset", int, location)
        if not 0 <= start < end:
            raise ValueError(f"{location}: invalid anchor offsets")
        anchors[anchor_id] = anchor
    if not anchors:
        raise ValueError(f"{path}/target/anchors: empty target")

    candidate = _field(run, "candidate", dict, path)
    units = _field(candidate, "semantic_units", list, path + "/candidate")
    received, bindings, seen = [], [], set()
    for index, unit in enumerate(units):
        pointer = f"{path}/candidate/semantic_units/{index}"
        requirement = _field(unit, "requirement", dict, pointer)
        _field(unit, "evidence", list, pointer)
        _field(unit, "issues", list, pointer)
        norms = list(_norms(requirement, "/requirement"))
        if not norms:
            raise ValueError(f"{pointer}/requirement: missing norm")
        for norm_pointer, norm in norms:
            location = pointer + norm_pointer
            anchor_id = _field(norm, "anchor_id", str, location)
            if anchor_id not in anchors:
                raise ValueError(f"{location}: unknown anchor {anchor_id}")
            if anchor_id in seen:
                raise ValueError(f"{location}: repeated norm for {anchor_id}")
            seen.add(anchor_id)
            bindings.append({"unit_pointer": pointer, "norm_pointer": norm_pointer,
                             "anchor": anchors[anchor_id]})
        received.append({"section_id": section_id, "unit_pointer": pointer, "unit": unit})

    missing = anchors.keys() - seen
    if missing:
        raise ValueError(f"{path}: uncovered target anchors: {sorted(missing)}")
    return received, bindings


def read_s2_result(path: str | Path) -> dict:
    """读取 result.json。文件级格式错误抛出 ValueError；按节报告交付及接收状态。

    semantic_units 中的 unit 原样保留。unit_pointer 相对于输入文件，
    norm_pointer 相对于 unit。仅 accepted 小节向两个输出列表提供条目。
    """
    data = read_json(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("stage") != "S2" or data.get("variant") != "section":
        raise ValueError("expected stage=S2 and variant=section")
    document_id = _field(data, "document_id", str, "")
    runs = _field(data, "runs", list, "")
    output = {"document_id": document_id, "semantic_units": [], "norm_bindings": [],
              "section_status": []}
    for index, run in enumerate(runs):
        run_path = f"/runs/{index}"
        status = {"run_index": index, "section_id": None}
        try:
            target = _field(run, "target", dict, run_path)
            section = _field(target, "section", dict, run_path + "/target")
            section_id = _field(section, "id", str, run_path + "/target/section")
            status["section_id"] = section_id
            if _field(run, "delivered", bool, run_path):
                units, bindings = _receive_section(run, target, section_id, run_path)
                output["semantic_units"].extend(units)
                output["norm_bindings"].extend(bindings)
                status["status"] = "accepted"
            else:
                status.update(status="not_delivered", s2_status=run.get("status"),
                              reason=run.get("reason"))
        except ValueError as error:
            status.update(status="rejected", reason=str(error))
        output["section_status"].append(status)
    return output
