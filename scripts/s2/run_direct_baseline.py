#!/usr/bin/env python3
"""RFC 9250 同模型直接提取：按冻结的小节输入，每节只提交一次生成请求。"""

import argparse
import hashlib
import json
from pathlib import Path
import sys
from time import monotonic
import tomllib

from jsonschema import ValidationError

ROOT = Path(__file__).resolve().parents[2]
for directory in ("src", "src/requirement-extraction"):
    sys.path.insert(0, str(ROOT / directory))

from checkpoint import _checkpoint
from llm_backend import LLMBackendError, LLMMessage, load_llm_backend, load_selected_env
from s2_section.runtime.validator import CONTRACTS, OUTPUT_SCHEMA, parse_candidate

FREEZE = ROOT / "output/experiments/s2-rfc9250-blind-001/freeze"
CONFIG = ROOT / "output/experiments/s2-section-workflow-4.2-20261118-001/chatanywhere.toml"


def direct_prompt(original):
    """从冻结的提取 Prompt 保留语义指导、四个示例和契约，替换多轮执行指令。"""
    def between(start, end):
        return original[original.index(start):original.index(end)].strip()

    return "\n\n".join((
        "按小节进行单次语义提取。依据 target.section 定位小节，通读 target.blocks 的全部直属正文，"
        "共同解析 target.anchors 中的全部目标，每个 anchor 恰好对应一个 norm。"
        "本次可引用的来源仅限 target.blocks 中的正文。一次提交完整候选 JSON。",
        between("### 1. 阅读目标与当前材料", "先检查当前正文和已有材料包"),
        between("### 2. 建立局部要求树", "### 3. 上下文依赖"),
        "### 3. 当前材料不足时\n\n若缺失的来源会改变语义判断，完成正文支持的部分，并在 issues 中记录具体缺口及影响。",
        between("缺口影响局部对象、条件或关系时", "已有材料和 IR 足以表达"),
        between("### 4. 关联证据并自检", "上下文工具返回后继续本次提取"),
        between("## 输出示例", "# S2 section 阶段协议"),
    ))


def frozen_inputs():
    raw = (FREEZE / "result.json").read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    manifest = json.loads((FREEZE / "manifest.json").read_bytes())
    if digest != manifest["sha256"]:
        raise ValueError("冻结记录与 manifest 不匹配")
    snapshot = json.loads(raw)
    inputs = []
    for run in snapshot["runs"]:
        system, user = run["sessions"][0]["messages"][:2]
        target = run["target"]
        if (system["role"], user["role"]) != ("system", "user") or json.loads(user["content"]) != {"target": target}:
            raise ValueError("首轮消息与冻结 target 不一致")
        inputs.append((target, user["content"], direct_prompt(system["content"]), run["steps"][0]["model"]))
    if (len({t["section"]["id"] for t, *_ in inputs}) != 22 or len(inputs) != 22
            or sum(len(t["anchors"]) for t, *_ in inputs) != 91):
        raise ValueError("预期 22 个不同小节、91 个 anchor")
    if len({(prompt, model) for _, _, prompt, model in inputs}) != 1:
        raise ValueError("冻结首轮的提示或模型不一致")
    return inputs, digest, snapshot["input_sha256"]


def generate_one(backend, target, user, prompt, expected_model):
    run = {"target": target, "versions": []}
    started = monotonic()
    try:
        response = backend.generate([LLMMessage("system", prompt), LLMMessage("user", user)],
                                    response_schema=OUTPUT_SCHEMA)
    except LLMBackendError as error:
        run.update(status="backend_error", error={k: error.details[k] for k in
                   ("category", "http_status", "cause_type") if k in error.details})
        return run
    finally:
        run["elapsed_seconds"] = monotonic() - started
    run.update(model=response.model, raw_response=response.content, usage=response.metadata.get("usage"),
               finish_reason=response.metadata.get("finish_reason"))
    if response.model != expected_model:
        run["status"] = "model_mismatch"
        return run
    try:
        if response.tool_calls:
            raise ValueError("单次提取收到意外的工具调用")
        candidate = parse_candidate(response.content, sources={b["id"]: b["text"] for b in target["blocks"]},
                                    anchors=target["anchors"], assemble_envelope=True)
    except (ValidationError, ValueError, TypeError) as error:
        run.update(status="invalid_candidate", validation_error=getattr(error, "message", str(error)))
    else:
        run.update(status="valid_candidate", versions=[{"version": 1, "candidate": candidate}])
    return run


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="离线检查全部输入、模型配置与 Schema")
    mode.add_argument("--output", type=Path, help="新建结果文件，每节结束后保存")
    parser.add_argument("--env-file", type=Path, help="仅加载本配置选用的凭证变量")
    args = parser.parse_args()
    inputs, digest, fingerprints = frozen_inputs()
    hashes = {}
    for path in (CONFIG, CONTRACTS / "output.schema.json"):
        expected = [v for k, v in fingerprints.items() if Path(k).name == path.name]
        actual = hashlib.sha256(path.read_bytes()).hexdigest()
        if expected != [actual]:
            raise ValueError(f"与冻结配置不符: {path.name}")
        hashes[path.name] = actual
    _, _, prompt, model = inputs[0]
    config = tomllib.loads(CONFIG.read_text())
    provider = config["providers"][config["provider"]]
    if provider["model"] != model:
        raise ValueError("配置模型与冻结首轮不同")
    if args.check:
        print(f"已核对 22 个小节、91 个 anchor，模型 {model}，格式 {provider['schema_mode']}")
        return 0
    if args.env_file:
        load_selected_env(args.env_file, provider["api_key_env"])
    backend = load_llm_backend(CONFIG)
    result = {"stage": "S2", "variant": "direct_single_call", "document_id": "RFC9250",
              "freeze_sha256": digest, "input_sha256": hashes, "system_prompt": prompt,
              "model": model, "status": "running", "runs": []}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False)
    for target, user, _, _ in inputs:
        run = generate_one(backend, target, user, prompt, model)
        result["runs"].append(run)
        _checkpoint(args.output, result)
        print(target["section"]["number"], run["status"], flush=True)
        if run["status"] == "model_mismatch":
            break
    success = all(run["status"] == "valid_candidate" for run in result["runs"])
    result["status"] = "completed" if success else "failed_or_invalid"
    _checkpoint(args.output, result)
    return int(not success)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError) as exc:
        sys.exit(str(exc))
