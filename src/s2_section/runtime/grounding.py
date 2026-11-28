"""在同一份 DocumentGraph 上执行逐项取证，维护当前小节的累计材料。"""

from dataclasses import asdict

from jsonschema import ValidationError

from llm_backend import LLMBackendError
from retrieval_tool_adapter import RetrievalToolAdapter
from retrieval_tools import GraphRetriever
from .validator import GROUNDING_SCHEMA, parse_grounding_report, validate_context_package


TOOL_ROUNDS = 4


class Grounding:
    def __init__(self, graph, target, record):
        self.graph = graph
        self.adapter = RetrievalToolAdapter(GraphRetriever(graph))
        self.sources = {}
        for block in target["blocks"]:
            if graph.blocks[block["id"]].text != block["text"]:
                raise ValueError("initial source differs from graph snapshot")
            self.sources[block["id"]] = block["text"]
        self.needs = {}
        self.record = record

    def blocks(self):
        return [{"id": key, "text": text} for key, text in self.sources.items()]

    def _tool_evidence(self, value):
        """保留导航结构；同一 Grounder 已见的正文可用块 ID 回查。"""
        if isinstance(value, dict):
            block = self.graph.blocks.get(value.get("id"))
            if block is not None and value.get("text") == block.text:
                if block.id in self.sources:
                    value = {key: child for key, child in value.items() if key != "text"}
                self.sources[block.id] = block.text
            return {key: self._tool_evidence(child) for key, child in value.items()}
        if isinstance(value, list):
            return [self._tool_evidence(child) for child in value]
        return value

    def resolve(self, needs, open_session):
        assigned = []
        for need in needs:
            key = f"N{len(self.needs) + 1}"
            self.needs[key] = need
            assigned.append({"need_id": key, "need": need})
        previous = self.record.get("context_package", {}).get("results", [])
        history = self.record["retrievals"]
        target = self.record["target"]
        initial_ids = {b["id"] for b in target["blocks"]}
        data = {"target": target, "needs": assigned,
                "additional_blocks": [b for b in self.blocks() if b["id"] not in initial_ids],
                "budget": {"tool_rounds": TOOL_ROUNDS}}
        if previous:
            data["results"] = previous
            data["retrieval_history"] = [
                {"call": h["call"], "status": h["status"]} for h in history
            ]
        session = open_session("context_grounding", data)
        pending = {item["need_id"] for item in assigned}
        verified = {}
        rounds = 0
        stop = "ERROR"
        detail = "取证中断，尚无有效评估。"
        while pending:
            tools = self.adapter.tools if rounds < TOOL_ROUNDS else ()
            try:
                response = session.generate(GROUNDING_SCHEMA, tools)
            except LLMBackendError:
                detail = "Grounder 模型调用失败，尚无有效评估。"
                break
            try:
                if response.tool_calls:
                    if not tools:
                        stop = "BUDGET_EXHAUSTED"
                        raise ValueError("retrieval tool budget exhausted; submit the assessed results")
                    session.check_tool_ids(response.tool_calls)
                    for call in response.tool_calls:
                        event = {"session": session.index, "call": asdict(call), "status": "running"}
                        history.append(event)
                        session.save()
                        try:
                            result = self.adapter.execute(call)
                            message = self._tool_evidence(result)
                            event["status"] = "completed"
                        except (ValueError, KeyError) as error:
                            result = {"error": str(error)}
                            message = result
                            event["status"] = "failed"
                        session.tool_result(call.id, message)
                        event["result"] = result
                        session.save()
                    rounds += 1
                    if rounds == TOOL_ROUNDS:
                        session.user("读取预算结束，请汇总当前已评估的项。")
                    continue
                rows = parse_grounding_report(response.content, need_ids=pending, sources=self.sources)
                cutoff = rounds == TOOL_ROUNDS
                for key, row in rows.items():
                    # 仅本次强制收尾前仍待评估的项受限；此前确认的项保留原结束原因。
                    reason = "BUDGET_EXHAUSTED" if cutoff else "COMPLETED"
                    verified[key] = {**row, "stop_reason": reason}
                pending.difference_update(rows)
                if cutoff:
                    stop = "BUDGET_EXHAUSTED"
                    detail = "读取预算用尽，该项尚无有效评估。"
                    break
                if pending:
                    raise ValueError(f"return results for remaining needs: {sorted(pending)}")
            except (ValidationError, TypeError, ValueError) as error:
                if not session.correct(response, error):
                    detail = "Grounder 未提交有效的完整报告。"
                    break

        results = list(previous)
        for item in assigned:
            row = verified.get(item["need_id"])
            if row is None:
                row = {"coverage": None, "block_ids": [], "detail": detail, "stop_reason": stop}
            results.append({**item, **row})
        package = {"blocks": self.blocks(), "results": results}
        validate_context_package(package, sources=self.sources, needs=self.needs)
        self.record["context_package"] = package
        session.save()
        return package
