"""新结构的独立复核与有界修正，不修改候选树，不把格式合法当作语义通过。"""

from dataclasses import asdict
import json
from pathlib import Path

from extraction_support import ExtractionAgentError, _check_tool_call
from llm_backend import LLMMessage
from review_output import REVIEW_SCHEMA, parse_review_output
from extraction_support import Provenance
from structured_requirement import parse_structured_output, used_context_ids
from structured_requirement_agent import StructuredRequirementAgent


REVIEW_PROMPT_PATH = Path(__file__).with_name("prompts") / "structured_requirement_review.txt"


class StructuredRequirementReviewer(StructuredRequirementAgent):
    """复用新提取器的来源核对和工具适配器，不调用旧格式的审核流程。"""

    def __init__(self, *, backend, retriever, max_rounds=12, max_validation_retries=2):
        super().__init__(backend=backend, retriever=retriever, max_rounds=max_rounds,
                         max_validation_retries=max_validation_retries, prompt_path=REVIEW_PROMPT_PATH)

    def review(self, anchor, units, *, context_trace=(), trace):
        block = self.retriever.get_block(anchor.block_id)
        start, end = anchor.start_offset, anchor.end_offset
        if (type(start) is not int or type(end) is not int
                or not 0 <= start < end <= len(block["text"])
                or block["text"][start:end] != anchor.keyword.value.replace("_", " ")):
            raise ValueError("invalid target keyword span")
        sources = {block["id"]: block["text"]}
        for entry in context_trace:
            for result in entry.get("tool_results", []):
                self._collect_sources(result["result"], sources)
        rows = [{key: unit[key] for key in ("requirement", "evidence", "issues")} for unit in units]
        parse_structured_output(json.dumps({"semantic_units": rows}), sources=sources)
        for index, (unit, row) in enumerate(zip(units, rows), 1):
            expected = asdict(Provenance(anchor.id, anchor.block_id, block["section_id"],
                                        anchor.keyword.value,
                                        tuple(used_context_ids(row, source_block_id=block["id"]))))
            # JSON 往返会把 tuple 变为 list，按 JSON 值比较，不接受错绑的来源或 SU。
            if (unit["semantic_unit_id"] != f"{anchor.id}:U{index}"
                    or json.dumps(unit["provenance"], sort_keys=True) != json.dumps(expected, sort_keys=True)):
                raise ValueError("candidate identity or provenance differs from target")
        candidate = {"semantic_units": rows}
        request = {
            "target": {"anchor": {"id": anchor.id, "keyword": anchor.keyword.value},
                       "block": block,
                       "marked_text": block["text"][:start] + "<target>" + block["text"][start:end]
                                      + "</target>" + block["text"][end:]},
            "candidate": candidate,
            "context_blocks": [{"id": key, "text": value} for key, value in sources.items()
                               if key != block["id"]],
        }
        messages = [LLMMessage("system", self.prompt),
                    LLMMessage("user", json.dumps(request, ensure_ascii=False))]
        seen_ids, seen_retrievals = set(), set()
        retries = 0
        for number in range(1, self.max_rounds + 1):
            entry = {"round": number, "status": "requesting", "finish_reason": None}
            trace.append(entry)
            response = self.backend.generate(messages, tools=self.adapter.tools, response_schema=REVIEW_SCHEMA)
            entry.update(status="received", model=response.model, content=response.content,
                         finish_reason=response.metadata.get("finish_reason"),
                         tool_calls=[asdict(call) for call in response.tool_calls], tool_results=[])
            if response.reasoning_content is not None:
                entry["reasoning_content"] = response.reasoning_content
            messages.append(LLMMessage("assistant", response.content, tool_calls=response.tool_calls,
                                       reasoning_content=response.reasoning_content))
            if not response.tool_calls:
                try:
                    report = parse_review_output(
                        response.content, candidate=candidate,
                        evidence={key: {"text": value} for key, value in sources.items()})
                except (ValueError, TypeError) as error:
                    entry.update(status="invalid", validation_error=str(error))
                    if retries >= self.max_validation_retries:
                        raise
                    retries += 1
                    messages.append(LLMMessage("user", json.dumps({
                        "validation_error": str(error),
                        "instruction": "Return the complete valid report. Use existing candidate paths "
                                       "and exact quotes from supplied source blocks. Do not drop a "
                                       "semantic concern merely to fix report formatting.",
                    }, ensure_ascii=False)))
                    continue
                entry["status"] = "validated"
                return report
            for call in response.tool_calls:
                _check_tool_call(call, seen_call_ids=seen_ids, seen_retrievals=seen_retrievals)
                try:
                    result = self.adapter.execute(call)
                except ValueError:
                    result = {"error": {"type": "invalid_retrieval",
                                        "message": "Check tool name and arguments."}}
                entry["tool_results"].append({"tool_call_id": call.id, "result": result})
                self._collect_sources(result, sources)
                messages.append(LLMMessage("tool", json.dumps(result, ensure_ascii=False), tool_call_id=call.id))
        raise ExtractionAgentError("structured review exceeded max_rounds")


class StructuredRequirementPipeline:
    """固定次数的生成、独立复核、按证据重提取；无法解决时保留而非强行放行。

    record 由调用方持有，checkpoint 在阶段边界保存，包括复核前的候选。
    accepted 只表示该版本通过自动复核且无已知缺口，不是正确性证明。
    """

    def __init__(self, *, backend, retriever, max_rounds=12, max_repairs=2):
        if type(max_repairs) is not int or max_repairs < 0:
            raise ValueError("max_repairs must be a nonnegative integer")
        self.extractor = StructuredRequirementAgent(
            backend=backend, retriever=retriever, max_rounds=max_rounds, max_validation_retries=2)
        self.reviewer = StructuredRequirementReviewer(
            backend=backend, retriever=retriever, max_rounds=max_rounds)
        self.max_repairs = max_repairs

    def run(self, anchor, *, record, checkpoint=lambda: None, resume=False):
        # 只恢复阶段边界，不重放远端会话。保留旧 trace，未完成阶段从新会话开始；
        # 已保存的提取/复核结果直接复用，因此修正次数也不会因续跑而重置。
        if not resume:
            record.update(anchor_id=anchor.id, attempts=[])
        else:
            record.setdefault("attempts", [])
            errors = {key: record.pop(key) for key in
                      ("error_type", "backend_error", "validation_error") if key in record}
            record.setdefault("resume_history", []).append(
                {"previous_status": record.get("status"), **errors})
        record["status"] = "running"
        context_trace = []
        feedback = None
        # 历史只交给修正提取器，用于识别相互矛盾的意见和语义退化。
        # 不增加候选 schema 字段，也不交给独立复核器；历史意见不是正确答案。
        repair_history = []
        for index in range(self.max_repairs + 1):
            if index < len(record["attempts"]):
                attempt = record["attempts"][index]
            else:
                attempt = {"index": index, "stage": "extraction", "extraction_trace": [], "review_trace": []}
                record["attempts"].append(attempt)
            if "extraction" not in attempt:
                checkpoint()
                extracted = self.extractor.extract(
                    anchor, trace=attempt["extraction_trace"],
                    context_trace=context_trace + list(attempt["extraction_trace"]), feedback=feedback)
                attempt["extraction"] = extracted
            extracted = attempt["extraction"]
            context_trace.extend(attempt["extraction_trace"])
            if "review" not in attempt:
                attempt["stage"] = "review"
                checkpoint()
                report = self.reviewer.review(
                    anchor, extracted["semantic_units"],
                    context_trace=context_trace + list(attempt["review_trace"]), trace=attempt["review_trace"])
                attempt.update(review=report, stage="reviewed")
            report = attempt["review"]
            context_trace.extend(attempt["review_trace"])
            checkpoint()
            units = extracted["semantic_units"]
            if report["decision"] == "pass":
                # 空提取或仍带缺口的候选不会成为供 S3 使用的已解析结果。
                record["status"] = "accepted" if units and not any(u["issues"] for u in units) else "unresolved"
                break
            if report["decision"] == "unresolved":
                record["status"] = "unresolved"
                break
            if index == self.max_repairs:
                record["status"] = "needs_revision"
                break
            feedback = {"candidate": {"semantic_units": [
                {key: unit[key] for key in ("requirement", "evidence", "issues")} for unit in units]},
                "review": report, "history": list(repair_history)}
            # 从已保存的 attempts 顺序重建，因此断点续跑与连续运行获得相同历史。
            repair_history.append({"candidate": feedback["candidate"], "review": report})
        checkpoint()
        return units if record["status"] == "accepted" else []
