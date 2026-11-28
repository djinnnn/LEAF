"""小节直属正文的目标组装与阶段调度。"""

from dataclasses import asdict
import json
from pathlib import Path
from time import monotonic

from jsonschema import ValidationError

from candidate_selection import select_bcp14_candidates
from llm_backend import LLMBackendError, LLMMessage, LLMTool
from retrieval_tools import GraphRetriever
from .grounding import Grounding
from .request_assembly import extraction_prompt, stage_prompt
from .validator import (
    CONTEXT_REQUEST_SCHEMA, OUTPUT_SCHEMA, REVIEW_SCHEMA,
    parse_candidate, parse_review, validate_context_delivery, validate_context_request,
)


S2_ROOT = Path(__file__).resolve().parents[1]
EXTRACTION_FILES = (
    S2_ROOT / "prompts/semantic_extraction.md",
    *(S2_ROOT / "contracts" / name for name in (
        "target_policy.md", "ir_semantics.md", "evidence_policy.md", "stage_protocol.md",
    )),
)


CONTEXT_TOOL = LLMTool(
    name="request_context",
    description="请求本次小节目标所需的原文，说明触发来源、引文、问题及语义影响。",
    parameters=CONTEXT_REQUEST_SCHEMA,
)


def _target_anchor(anchor, text):
    start, end = anchor.start_offset, anchor.end_offset
    if (type(start) is not int or type(end) is not int
            or not 0 <= start < end <= len(text)
            or text[start:end] != anchor.keyword.value.replace("_", " ")):
        raise ValueError("invalid target keyword span")
    return {"id": anchor.id, "block_id": anchor.block_id, "keyword": anchor.keyword.value,
            "start_offset": start, "end_offset": end}


def make_targets(graph, *, document_id, section_ids=None):
    """沿用公共目标筛选，将全部合格 anchors 按直属小节分组。"""
    grouped = {}
    for anchor in select_bcp14_candidates(graph, document_id=document_id):
        section_id = graph.blocks[anchor.block_id].section_id
        grouped.setdefault(section_id, []).append(anchor)
    selected = list(grouped) if section_ids is None else list(section_ids)
    if not selected or len(selected) != len(set(selected)):
        raise ValueError("select a nonempty set of unique sections")
    if any(section_id not in grouped for section_id in selected):
        raise ValueError("section has no eligible BCP 14 targets in this document")

    retriever = GraphRetriever(graph)
    targets = []
    for section_id in selected:
        section = retriever.get_section(section_id)
        blocks = section["blocks"]
        block_order = {block["id"]: index for index, block in enumerate(blocks)}
        anchors = [_target_anchor(anchor, graph.blocks[anchor.block_id].text)
                   for anchor in grouped[section_id]]
        anchors.sort(key=lambda anchor: (block_order[anchor["block_id"]], anchor["start_offset"]))
        if len({anchor["id"] for anchor in anchors}) != len(anchors):
            raise ValueError("duplicate target anchor IDs")
        targets.append({"section": section["section"], "blocks": blocks, "anchors": anchors})
    return targets


def run_extraction(target, *, backend):
    """运行首轮提取并保存候选或补充原文请求，以及需要继续处理的阶段。"""
    messages = [
        LLMMessage("system", extraction_prompt(S2_ROOT)),
        LLMMessage("user", json.dumps({"target": target}, ensure_ascii=False)),
    ]
    step = {"stage": "extraction"}
    record = {"target": target, "stage": "extraction", "status": "running", "steps": [step]}
    started = monotonic()
    try:
        response = backend.generate(messages, tools=(CONTEXT_TOOL,), response_schema=OUTPUT_SCHEMA)
    except LLMBackendError as error:
        step["elapsed_seconds"] = monotonic() - started
        step["backend_error"] = {
            "message": "LLM backend call failed",
            **{key: value for key, value in error.details.items()
               if key in ("category", "http_status", "cause_type", "message")},
        }
        record["status"] = "failed"
        return record

    step["elapsed_seconds"] = monotonic() - started
    step["model"] = response.model
    step["usage"] = response.metadata.get("usage")
    step["response"] = {
        "content": response.content,
        # 与工具接口一致，参数以 JSON 文本保存，便于记录无效参数的校验失败。
        "tool_calls": [
            {"id": call.id, "name": call.name,
             "arguments": json.dumps(dict(call.arguments), ensure_ascii=False)}
            for call in response.tool_calls
        ],
        "finish_reason": response.metadata.get("finish_reason"),
    }
    sources = {block["id"]: block["text"] for block in target["blocks"]}
    try:
        if response.tool_calls:
            requests = []
            seen_ids = set()
            for call in response.tool_calls:
                if call.name != "request_context":
                    raise ValueError(f"unexpected tool {call.name!r}")
                if not call.id or call.id in seen_ids:
                    raise ValueError("tool call IDs must be nonempty and unique")
                seen_ids.add(call.id)
                validate_context_request(call.arguments, sources=sources)
                requests.append({"tool_call_id": call.id, "request": dict(call.arguments)})
            step["context_requests"] = requests
            record.update(status="pending", stage="context_grounding", pending_stage="context_grounding")
        else:
            candidate = parse_candidate(response.content, sources=sources, anchors=target["anchors"],
                                        assemble_envelope=True)
            step["candidate"] = candidate
            record["candidate"] = candidate
            record.update(status="pending", stage="review", pending_stage="review")
    except (ValueError, TypeError, ValidationError) as error:
        step["validation_error"] = getattr(error, "message", str(error))
        record["status"] = "failed"
    return record


class _Session:
    """一次生成或复核会话；同一消息历史接收工具结果和一次校验反馈。"""

    def __init__(self, stage, data, backend, record, save):
        self.backend = backend
        self.record = record
        self.save = save
        self.stage = stage
        self.index = len(record["sessions"])
        self.messages = []
        self.corrected = False
        self.log = {"stage": stage, "version": len(record["versions"]), "messages": []}
        record["sessions"].append(self.log)
        self.append(LLMMessage("system", stage_prompt(S2_ROOT, stage)))
        self.user(data)

    def append(self, message):
        self.messages.append(message)
        self.log["messages"].append(asdict(message))

    def user(self, value):
        content = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        self.append(LLMMessage("user", content))

    def tool_result(self, call_id, value):
        self.append(LLMMessage("tool", json.dumps(value, ensure_ascii=False), tool_call_id=call_id))

    def generate(self, schema, tools):
        step = {"stage": self.stage, "session": self.index, "input_messages": len(self.messages),
                "tools": [tool.name for tool in tools], "status": "running"}
        self.record["stage"] = self.stage
        self.record["steps"].append(step)
        self.save()
        started = monotonic()
        try:
            response = self.backend.generate(self.messages, tools=tools, response_schema=schema)
        except LLMBackendError as error:
            step.update(status="failed", backend_error={
                key: value for key, value in error.details.items()
                if key in ("category", "http_status", "cause_type", "message")
            })
            raise
        else:
            self.append(LLMMessage("assistant", response.content, tool_calls=response.tool_calls,
                                   reasoning_content=response.reasoning_content))
            step.update(status="completed", model=response.model, usage=response.metadata.get("usage"),
                        finish_reason=response.metadata.get("finish_reason"))
            return response
        finally:
            step["elapsed_seconds"] = monotonic() - started
            totals = self.record["usage_by_stage"][self.stage]
            totals["calls"] += 1
            usage = step.get("usage") or {}
            for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
                if isinstance(usage.get(key), int):
                    totals[key] += usage[key]
            if not all(isinstance(usage.get(k), int)
                       for k in ("prompt_tokens", "completion_tokens", "total_tokens")):
                totals["calls_without_full_usage"] += 1
            self.save()

    @staticmethod
    def check_tool_ids(calls):
        ids = [call.id for call in calls]
        if not all(ids) or len(set(ids)) != len(ids):
            raise ValueError("tool call IDs must be nonempty and unique within a turn")

    def correct(self, response, error):
        message = getattr(error, "message", str(error))
        self.record["steps"][-1]["validation_error"] = message
        if self.corrected:
            return False
        self.corrected = True
        feedback = {"validation_error": message, "instruction": "请根据反馈重新提交完整结果。"}
        if response.tool_calls:
            try:
                self.check_tool_ids(response.tool_calls)
            except ValueError:
                # 无法逐项应答的工具帧保留在检查点，续接时从该次响应之前重试。
                self.messages.pop()
                self.log.setdefault("discarded_responses", []).append(self.log["messages"].pop())
                self.user(feedback)
            else:
                for call in response.tool_calls:
                    self.tool_result(call.id, feedback)
        else:
            self.user(feedback)
        self.save()
        return True


def _context_delivery(package, visible, sources, *, need_ids=None, include_remaining=True):
    """从累计快照投递本次结果。并行工具的最后一条回复也带上尚未归入结果的新正文。"""
    results = package["results"]
    if need_ids is not None:
        results = [row for row in results if row["need_id"] in need_ids]
        if {row["need_id"] for row in results} != set(need_ids):
            raise ValueError("context delivery is missing a requested result")
    cited = {key for row in results for key in row["block_ids"]}
    blocks = [block for block in package["blocks"] if block["id"] not in visible
              and (include_remaining or block["id"] in cited)]
    delivery = {"new_blocks": blocks, "results": results}
    visible.update(validate_context_delivery(delivery, visible=visible, sources=sources))
    return delivery


def _stage(stage, data, open_session, ground):
    visible = {b["id"]: b["text"] for b in data["target"]["blocks"]}
    if "context_package" in data:
        data = dict(data)
        data["context_delivery"] = _context_delivery(data.pop("context_package"), visible, ground.sources)
    session = open_session(stage, data)
    review = stage == "review"
    grounded = False
    while True:
        response = session.generate(REVIEW_SCHEMA if review else OUTPUT_SCHEMA,
                                    () if review else (CONTEXT_TOOL,))
        try:
            if review:
                if response.tool_calls:
                    raise ValueError("Reviewer must submit needs through its report")
                report = parse_review(response.content, candidate=data["candidate"], sources=visible)
                session.log.setdefault("reports", []).append(report)
                if report["decision"] != "NEED_CONTEXT" or grounded:
                    return report
                needs = report["needs"]
            elif response.tool_calls:
                session.check_tool_ids(response.tool_calls)
                if grounded:
                    raise ValueError("context round already used; finish with the supplied material")
                needs = []
                for call in response.tool_calls:
                    if call.name != CONTEXT_TOOL.name:
                        raise ValueError(f"unexpected tool: {call.name}")
                    validate_context_request(call.arguments, sources=visible)
                    needs.extend(call.arguments["needs"])
            else:
                return parse_candidate(response.content, sources=visible,
                                       anchors=data["target"]["anchors"], assemble_envelope=True)
        except (TypeError, ValueError, ValidationError) as error:
            if session.correct(response, error):
                continue
            if grounded and response.tool_calls and not review:
                raise _BudgetStop("context_round_limit") from error
            raise
        grounded = True
        first_id = len(ground.needs) + 1
        requests = []
        if review:
            requests.append({"need_ids": [f"N{i}" for i in range(first_id, first_id + len(needs))]})
        else:
            for call in response.tool_calls:
                end = first_id + len(call.arguments["needs"])
                requests.append({"tool_call_id": call.id, "need_ids": [f"N{i}" for i in range(first_id, end)]})
                first_id = end
        session.log.setdefault("context_requests", []).extend(requests)
        package = ground.resolve(needs, open_session)
        for index, request in enumerate(requests):
            delivery = _context_delivery(package, visible, ground.sources, need_ids=request["need_ids"],
                                         include_remaining=index + 1 == len(requests))
            if review:
                session.user({"context_delivery": delivery})
            else:
                session.tool_result(request["tool_call_id"], delivery)
        session.save()


class _BudgetStop(Exception):
    pass


def run_workflow(target, *, backend, graph, checkpoint=None):
    """按一个小节运行完整闭环，每个合格候选从新的 Review 会话开始。"""
    record = {"target": target, "stage": "extraction", "status": "running", "delivered": False,
              "steps": [], "sessions": [], "retrievals": [], "versions": [], "repair_count": 0}
    record["usage_by_stage"] = {
        name: dict(calls=0, calls_without_full_usage=0, prompt_tokens=0,
                   completion_tokens=0, total_tokens=0)
        for name in ("extraction", "context_grounding", "review", "repair")
    }

    def save():
        if checkpoint is not None:
            checkpoint(record)

    def open_session(stage, data):
        return _Session(stage, data, backend, record, save)

    def execute(stage, **fields):
        data = {"target": target, **fields}
        if "context_package" in record:
            data["context_package"] = record["context_package"]
        return _stage(stage, data, open_session, ground)

    ground = Grounding(graph, target, record)
    try:
        candidate = execute("extraction")
        while True:
            version = {"version": len(record["versions"]) + 1, "candidate": candidate}
            record["versions"].append(version)
            save()
            report = execute("review", candidate=candidate)
            version["review"] = report
            decision = report["decision"]
            if decision == "ACCEPT":
                record.update(status="completed", delivered=True, candidate=candidate)
                break
            if decision == "UNRESOLVED":
                record.update(status="unresolved", reason="semantic_unresolved")
                break
            if decision == "NEED_CONTEXT":
                raise _BudgetStop("review_context_round_limit")
            if record["repair_count"]:
                raise _BudgetStop("semantic_repair_limit")
            record["repair_count"] = 1
            candidate = execute("repair", candidate=candidate, review=report)
    except _BudgetStop as error:
        record.update(status="stopped", reason=str(error))
    except LLMBackendError:
        record.update(status="failed", reason="backend_error")
    except (TypeError, ValueError, ValidationError) as error:
        record.update(status="failed", reason="validation_error",
                      error=getattr(error, "message", str(error)))
    save()
    return record
