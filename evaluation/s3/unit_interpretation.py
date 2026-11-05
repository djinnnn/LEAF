"""Independent, source-frozen S3 interpretation experiment (no production changes)."""
from collections import Counter
from copy import deepcopy
import json
from pathlib import Path
import random
import statistics
import time
import uuid

from structured_input import digest, load_structured
from scoped_semantic_recovery import OPERATOR_SEMANTICS
from llm_backend import LLMBackendError, LLMMessage

ROOT = Path(__file__).resolve().parents[2]
RUBRIC = ROOT / "evaluation/s3/cases/unit-interpretation-rubric.json"
PROMPT = ROOT / "evaluation/s3/prompts/unit_interpretation.txt"
LOCAL_FIELDS = {"subject_objects", "conditions", "normative_strength", "requirement", "branches", "timing"}


def write_new(path, value):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def unit_id(short):
    return f"RFC9250:section-{short}:U1"


def prepare(s2, graph):
    rubric = json.loads(RUBRIC.read_text())
    packet = load_structured(s2, graph_path=graph)
    if len(packet["units"]) != 84 or any(packet[k] != rubric[k] for k in
            ("source_s2_sha256", "source_graph_sha256")):
        raise ValueError("rubric requires the frozen 84-unit source")
    blocks = {b["id"]: b["text"] for b in json.loads(graph.read_text())["blocks"]}
    inputs = {}
    for criteria in rubric["units"]:
        uid = unit_id(criteria["id"])
        unit = next(u for u in packet["units"] if u["semantic_unit_id"] == uid)
        # Include already-used definitions, even those not cited by an evidence entry.
        sources = {e["source_id"] for e in unit["evidence"]}
        sources.update(unit["provenance"]["used_context_ids"])
        sources.add(unit["provenance"]["source_block_id"])
        inputs[uid] = {"unit": deepcopy(unit),
                       "nodes": [n for n in packet["nodes"] if n["unit_id"] == uid],
                       "bindings": [b for b in packet["bindings"] if b["unit_id"] == uid],
                       "sources": [{"source_id": s, "text": blocks[s]} for s in sorted(sources)]}
    schedule = []
    ids = list(inputs)
    # Rotate the position of the whole call: before, halfway through, after singles.
    # Every arm retains exactly the same per-unit order across all three repeats.
    for repeat, position in enumerate((0, 6, 12), 1):
        calls = [{"arm": "unit", "unit_ids": [uid]} for uid in ids]
        calls.insert(position, {"arm": "whole", "unit_ids": ids})
        for call in calls:
            schedule.append({"id": f"request-{len(schedule)+1:02d}", "repeat": repeat, **call})
    files = [Path(__file__), PROMPT, RUBRIC, ROOT / "scripts/s3/experiment_unit_interpretation.py",
             ROOT / "src/s3/structured_input.py", ROOT / "src/llm_backend.py",
             ROOT / "evaluation/s3/scoped_semantic_recovery.py"]
    return {"experiment": rubric["experiment"], "source_s2_sha256": packet["source_s2_sha256"],
            "source_graph_sha256": packet["source_graph_sha256"], "rubric": rubric,
            "prompt": PROMPT.read_text(), "inputs": inputs, "schedule": schedule,
            "operator_semantics": OPERATOR_SEMANTICS, "planned_calls": 39,
            "automatic_repairs": 0, "automatic_retries": 0,
            "implementation_sha256": {str(p.relative_to(ROOT)): digest(p.read_bytes()) for p in files}}


def payload(plan, spec):
    return {"units": [plan["inputs"][uid] for uid in spec["unit_ids"]],
            "operator_semantics": plan["operator_semantics"]}


def audit(proposal, supplied):
    """Check shape, exact call accounting, local scope and literal evidence, not entailment."""
    expected = {x["unit"]["semantic_unit_id"]: x for x in supplied["units"]}
    errors, valid, seen, call_valid = [], [], [], []
    if not isinstance(proposal, dict) or set(proposal) != {"interpretations"} or not isinstance(proposal["interpretations"], list):
        return {"passed": False, "errors": ["invalid envelope"], "complete_units": [], "call_valid_units": []}
    for entry in proposal["interpretations"]:
        uid = entry.get("unit_id") if isinstance(entry, dict) else None
        if not isinstance(uid, str) or uid not in expected:
            errors.append("unknown or malformed unit")
            continue
        seen.append(uid)
        before = len(errors)
        data = expected[uid]
        nodes = {n["id"] for n in data["nodes"]}
        calls = {n["id"] for n in data["nodes"] if n["kind"] == "call"}
        sources = {s["source_id"]: " ".join(s["text"].split()) for s in data["sources"]}

        def fail(why):
            errors.append(f"{uid}: {why}")

        def nonempty(value):
            return isinstance(value, str) and bool(value.strip())

        def refs(value):
            return (isinstance(value, list) and bool(value) and all(isinstance(v, str) and v in nodes for v in value)
                    and len(value) == len(set(value)))

        if set(entry) != {"unit_id", "local", "calls", "gaps", "basis"}:
            fail("entry fields")
        local = entry.get("local")
        if not isinstance(local, dict) or set(local) != LOCAL_FIELDS or not all(nonempty(v) for v in local.values()):
            fail("local fields")
        call_before = len(errors)
        entries = entry.get("calls")
        found = []
        if not isinstance(entries, list):
            fail("calls not list")
        else:
            for c in entries:
                if (not isinstance(c, dict) or set(c) != {"node_id", "meaning", "role"}
                        or not nonempty(c.get("node_id")) or c["node_id"] not in calls
                        or not nonempty(c.get("meaning")) or not nonempty(c.get("role"))):
                    fail("invalid call reference/meaning/role")
                else:
                    found.append(c["node_id"])
            if Counter(found) != Counter(calls):
                fail("call omissions/duplicates")
        gaps = entry.get("gaps")
        if not isinstance(gaps, list):
            fail("gaps not list")
        else:
            for gap in gaps:
                if (not isinstance(gap, dict) or set(gap) != {"description", "node_ids"}
                        or not nonempty(gap.get("description")) or not refs(gap.get("node_ids"))):
                    fail("gap fields/scope")
        basis = entry.get("basis")
        covered = set()
        if not isinstance(basis, list) or not basis:
            fail("missing basis")
        else:
            for b in basis:
                if (not isinstance(b, dict) or set(b) != {"node_ids", "source_id", "quote"}
                        or not refs(b.get("node_ids")) or not nonempty(b.get("source_id"))
                        or not nonempty(b.get("quote"))
                        or " ".join(b["quote"].split()) not in sources.get(b["source_id"], "")):
                    fail("invalid evidence/scope")
                else:
                    covered.update(b["node_ids"])
            if not calls <= covered:
                fail("call evidence missing")
        if len(errors) == call_before:
            call_valid.append(uid)
        if len(errors) == before:
            valid.append(uid)
    duplicates = {uid for uid, count in Counter(seen).items() if count > 1}
    if seen != list(expected):
        errors.append("unit omissions/duplicates/order")
    return {"passed": not errors, "errors": errors,
            "complete_units": [u for u in valid if u not in duplicates],
            "call_valid_units": [u for u in call_valid if u not in duplicates]}


def execute(plan, backend, directory):
    """One attempt per scheduled request; network failures do not abort later calls."""
    started_run = time.monotonic()
    calls_dir = directory / "calls"
    calls_dir.mkdir()
    for spec in plan["schedule"]:
        content = encode(payload(plan, spec))
        messages = [LLMMessage("system", plan["prompt"]), LLMMessage("user", content)]
        record = {**spec, "status": "requesting", "input_characters": len(plan["prompt"]) + len(content),
                  "request_sha256": digest(encode([{"role": m.role, "content": m.content} for m in messages]).encode()),
                  "configured_model": backend.model}
        # A durable marker makes an interrupted request visible; no resume/retry command.
        write_new(calls_dir / f"{spec['id']}.started.json", record)
        print(json.dumps({"call": spec["id"], "status": "requesting"}), flush=True)
        started = time.monotonic()
        try:
            response = backend.generate(messages)
        except LLMBackendError as error:
            record.update(status="backend_error", backend_error={k: v for k, v in error.details.items()
                          if k in {"category", "http_status", "cause_type"}})
        else:
            raw = response.content or ""
            secret = getattr(backend, "_api_key", None)
            record.update(status="received", response_model=response.model,
                          output_characters=len(raw), finish_reason=response.metadata.get("finish_reason"),
                          usage={k: v for k, v in (response.metadata.get("usage") or {}).items()
                                 if k in {"prompt_tokens", "completion_tokens", "total_tokens"} and type(v) is int})
            if secret and secret in raw:
                record.update(status="rejected_sensitive_response", raw_response_withheld=True)
            else:
                record["content"] = raw
                try:
                    proposal = json.loads(raw)  # No fence stripping, repair, or second request.
                    record["proposal"] = proposal
                    record["audit"] = audit(proposal, payload(plan, spec))
                    if response.tool_calls:
                        record["audit"]["passed"] = False
                        record["audit"]["errors"].append("unexpected tool calls")
                    record["status"] = "valid" if record["audit"]["passed"] else "invalid_output"
                except (ValueError, TypeError):
                    record.update(status="invalid_output", audit={"passed": False,
                                  "errors": ["invalid JSON"], "complete_units": [], "call_valid_units": []})
        record["elapsed_seconds"] = round(time.monotonic() - started, 3)
        write_new(calls_dir / f"{spec['id']}.json", record)
        print(json.dumps({"call": spec["id"], "status": record["status"]}), flush=True)
    write_new(directory / "execution.json", {"wall_seconds": round(time.monotonic()-started_run, 3),
                                            "attempted_calls": len(plan["schedule"])})


def load_calls(directory):
    return [json.loads(p.read_text()) for p in sorted((directory / "calls").glob("request-??.json"))]


def metrics(plan, calls):
    result = {}
    for arm in ("whole", "unit"):
        rows = [c for c in calls if c["arm"] == arm]
        received = [c for c in rows if "output_characters" in c]
        lengths = [c["output_characters"] for c in received]
        planned = [s for s in plan["schedule"] if s["arm"] == arm]
        expected_units = sum(len(s["unit_ids"]) for s in planned)
        complete = sum(len(c.get("audit", {}).get("complete_units", [])) for c in rows)
        valid_refs = sum(len(c.get("audit", {}).get("call_valid_units", [])) for c in rows)
        result[arm] = {
            "planned_calls": len(planned), "attempted_calls": len(rows), "completed_responses": len(received),
            "expected_units": expected_units, "complete_units": complete,
            "accounting_rate": complete / expected_units, "call_reference_rate": valid_refs / expected_units,
            "structure_success_rate": sum(c.get("audit", {}).get("passed", False) for c in received) / len(received) if received else None,
            "confirmed_truncations": sum(c.get("finish_reason") == "length" for c in received),
            "unknown_stop_reasons": sum(not c.get("finish_reason") for c in received),
            "network_failures": sum(c.get("backend_error", {}).get("category") in {"connection_error", "timeout", "response_read_error"} for c in rows),
            "backend_errors": sum(c["status"] == "backend_error" for c in rows),
            "output_max_characters": max(lengths) if lengths else None,
            "output_median_characters": statistics.median(lengths) if lengths else None,
            "total_output_characters": sum(lengths), "total_input_characters": sum(c["input_characters"] for c in rows),
            "request_seconds": round(sum(c["elapsed_seconds"] for c in rows), 3),
            "tokens": {k: {"reported_sum": sum(c.get("usage", {}).get(k, 0) for c in rows),
                           "reporting_calls": sum(k in c.get("usage", {}) for c in rows)}
                       for k in ("prompt_tokens", "completion_tokens", "total_tokens")}}
    w, u = result["whole"], result["unit"]
    eligible = all(r["attempted_calls"] == r["planned_calls"] and r["completed_responses"] == r["planned_calls"]
                   and r["accounting_rate"] == 1 and r["structure_success_rate"] == 1
                   and r["confirmed_truncations"] == 0 and r["unknown_stop_reasons"] == 0 for r in (w, u))
    eligible = eligible and all(c.get("finish_reason") == "stop" for c in calls)
    result["length_comparison_eligible"] = eligible
    result["maximum_output_reduction"] = 1-u["output_max_characters"]/w["output_max_characters"] if eligible and w["output_max_characters"] else None
    result["semantic_review"] = "pending_human_review"
    return result


def repeat_groups(key, uid):
    groups = [{"sample_ids": [sid for sid, row in key.items() if row["unit_id"] == uid and row["arm"] == arm],
               "key_semantics_consistent": None} for arm in ("whole", "unit")]
    random.SystemRandom().shuffle(groups)
    return groups


def blind_materials(plan, calls, directory):
    """Remove arm, repeat, request identity and batch neighbors before human scoring."""
    rows, key, reviews = [], {}, []
    by_id = {c["id"]: c for c in calls}
    rubrics = {unit_id(r["id"]): r for r in plan["rubric"]["units"]}
    for spec in plan["schedule"]:
        call = by_id.get(spec["id"], {})
        proposal = call.get("proposal")
        entries = proposal.get("interpretations", []) if isinstance(proposal, dict) else []
        if not isinstance(entries, list):
            entries = []
        for uid in spec["unit_ids"]:
            candidates = [e for e in entries if isinstance(e, dict) and e.get("unit_id") == uid]
            sample_id = uuid.uuid4().hex
            interpretation = candidates[0] if len(candidates) == 1 else None
            key[sample_id] = {"call_id": spec["id"], "arm": spec["arm"], "repeat": spec["repeat"], "unit_id": uid}
            rows.append({"sample_id": sample_id, "unit_id": uid, "interpretation": interpretation})
            reviews.append({"sample_id": sample_id,
                            "checkpoints": [None]*len(rubrics[uid]["checkpoints"]),
                            "critical_errors": [], "unsupported_inferences": [],
                            "required_gaps_reported": [None]*len(rubrics[uid]["required_gaps"]),
                            "excess_unknowns": [], "notes": ""})
    random.SystemRandom().shuffle(rows)
    positions = {r["sample_id"]: i for i, r in enumerate(rows)}
    reviews.sort(key=lambda r: positions[r["sample_id"]])
    review_dir = directory / "blind-review"
    review_dir.mkdir()
    write_new(review_dir / "samples.json", rows)
    write_new(review_dir / "sources-and-rubric.json", {"inputs": plan["inputs"], "rubric": plan["rubric"]})
    write_new(review_dir / "review-template.json", {"reviewer": "", "human_review": False, "samples": reviews,
        "comparisons": [{"unit_id": uid, "repeat_groups": repeat_groups(key, uid), "differences": []}
                        for uid in plan["inputs"]]})
    write_new(directory / "private-review-key.json", key)
    (review_dir / "README.txt").write_text(
        "人工复核者只读取此目录。不要读取上层 experiment/calls/private-review-key/report。\n"
        "先按冻结检查表逐样本评分，再比较同单位六份结果。布尔字段填 true/false；缺失输出各点 false，"
        "网络缺失不填写语义错误。记录每个错误和过度未知的具体依据；相应检查点必须 false。\n"
        "differences 每项须含 sample_ids（至少两份）、source_quote、explanations（各份解释摘录）、judgment。"
        "repeat_groups 隐藏组别名称；各自判断三轮结果有无改变关键语义的分歧。跨组差异另记 differences。不能完成则保留 null。\n"
        "完成后填写 reviewer、human_review=true，另存 completed-review.json，再运行 report 子命令。\n",
        encoding="utf-8")


def grade_review(plan, calls, review, key):
    if review.get("human_review") is not True or not str(review.get("reviewer", "")).strip():
        raise ValueError("human reviewer identification required")
    rows = review.get("samples", [])
    if Counter(r["sample_id"] for r in rows) != Counter(key.keys()):
        raise ValueError("every blinded sample must be reviewed exactly once")
    criteria = {unit_id(r["id"]): r for r in plan["rubric"]["units"]}
    by_id = {c["id"]: c for c in calls}
    totals = {arm: {"passed": 0, "applicable": 0, "critical_errors": 0, "unsupported_inferences": 0,
                    "missing_required_gaps": 0, "excess_unknowns": 0} for arm in ("unit", "whole")}
    for row in rows:
        mapping = key[row["sample_id"]]
        rubric = criteria[mapping["unit_id"]]
        for field, length in (("checkpoints", len(rubric["checkpoints"])),
                              ("required_gaps_reported", len(rubric["required_gaps"]))):
            values = row.get(field)
            if not isinstance(values, list) or len(values) != length or any(type(v) is not bool for v in values):
                raise ValueError("incomplete human checkpoint/gap scores")
        call = by_id.get(mapping["call_id"], {})
        proposal = call.get("proposal")
        entries = proposal.get("interpretations", []) if isinstance(proposal, dict) else []
        present = isinstance(entries, list) and sum(isinstance(e, dict) and e.get("unit_id") == mapping["unit_id"] for e in entries) == 1
        if not present and (any(row["checkpoints"]) or row["critical_errors"] or row["unsupported_inferences"]):
            raise ValueError("missing outputs cannot pass or count as semantic errors")
        score = totals[mapping["arm"]]
        score["passed"] += sum(row["checkpoints"])
        score["applicable"] += len(row["checkpoints"])
        score["missing_required_gaps"] += row["required_gaps_reported"].count(False)
        for field in ("critical_errors", "unsupported_inferences", "excess_unknowns"):
            if not isinstance(row[field], list) or any(not isinstance(v, str) or not v.strip() for v in row[field]):
                raise ValueError("error findings require explicit explanations")
            score[field] += len(row[field])
        if row["excess_unknowns"] and all(row["checkpoints"]):
            raise ValueError("excessive uncertainty must lose checkpoint credit")
    comparisons = review.get("comparisons", [])
    if Counter(r["unit_id"] for r in comparisons) != Counter(plan["inputs"].keys()):
        raise ValueError("all units require a consistency review")
    stable = []
    for row in comparisons:
        groups = row.get("repeat_groups")
        if not isinstance(groups, list) or len(groups) != 2 or not isinstance(row.get("differences"), list):
            raise ValueError("incomplete consistency review")
        expected_groups = {frozenset(g["sample_ids"]) for g in repeat_groups(key, row["unit_id"])}
        if any(not isinstance(g.get("sample_ids"), list) or
               not all(isinstance(s, str) for s in g["sample_ids"]) or
               len(set(g["sample_ids"])) != len(g["sample_ids"]) or
               type(g.get("key_semantics_consistent")) is not bool for g in groups):
            raise ValueError("incomplete repetition scores")
        if {frozenset(g["sample_ids"]) for g in groups} != expected_groups:
            raise ValueError("repetition groups changed")
        stable.extend(g["key_semantics_consistent"] for g in groups)
        if not all(g["key_semantics_consistent"] for g in groups) and not row["differences"]:
            raise ValueError("inconsistency requires documented differences")
        for difference in row["differences"]:
            ids = difference.get("sample_ids", [])
            if (len(set(ids)) < 2 or any(i not in key or key[i]["unit_id"] != row["unit_id"] for i in ids)
                    or any(not difference.get(k) for k in ("source_quote", "explanations", "judgment"))):
                raise ValueError("differences require compared samples, source and rationale")
    for value in totals.values():
        value["checkpoint_rate"] = value["passed"] / value["applicable"]
    totals["stable"] = all(stable)
    return totals


def structural_differences(plan, calls):
    """Pair only mechanically detected failures; never label prose differences as errors."""
    findings = []

    def entry(call, uid):
        proposal = call.get("proposal")
        rows = proposal.get("interpretations", []) if isinstance(proposal, dict) else []
        matches = [r for r in rows if isinstance(r, dict) and r.get("unit_id") == uid] if isinstance(rows, list) else []
        return matches[0] if len(matches) == 1 else None

    for call in calls:
        if call.get("audit", {}).get("passed"):
            continue
        errors = call.get("audit", {}).get("errors", [call["status"]])
        for uid in call["unit_ids"]:
            if uid in call.get("audit", {}).get("complete_units", []):
                continue
            counterpart = next((c for c in calls if c["arm"] != call["arm"]
                                and c["repeat"] == call["repeat"] and uid in c["unit_ids"]), None)
            own = entry(call, uid)
            data = plan["inputs"][uid]
            expected = {n["id"]: n for n in data["nodes"] if n["kind"] == "call"}
            calls_field = own.get("calls", []) if own else []
            seen = [c["node_id"] for c in calls_field if isinstance(c, dict) and isinstance(c.get("node_id"), str)] if isinstance(calls_field, list) else []
            findings.append({"unit_id": uid, "repeat": call["repeat"], "failed_arm": call["arm"],
                             "call_id": call["id"], "counterpart_call_id": counterpart["id"] if counterpart else None,
                             "errors": [e for e in errors if e.startswith(uid) or not e.startswith("RFC9250:")],
                             "source_evidence": data["unit"].get("evidence", []),
                             "missing_call_nodes": [expected[n] for n in expected if n not in seen],
                             "unexpected_call_ids": sorted(set(seen)-set(expected)),
                             "duplicated_call_ids": sorted(n for n, count in Counter(seen).items() if count > 1),
                             "interpretation": own, "counterpart_interpretation": entry(counterpart, uid) if counterpart else None,
                             "judgment": "结构/引用差异由程序确认；不自动计为关键语义错误。无可解析解释时不修复原响应。"})
    return findings


def report(directory, destination, review_path=None):
    plan = json.loads((directory / "experiment.json").read_text())
    calls = load_calls(directory)
    summary = metrics(plan, calls)
    review = json.loads(review_path.read_text()) if review_path else None
    if review:
        key = json.loads((directory / "private-review-key.json").read_text())
        summary["semantic_review"] = grade_review(plan, calls, review, key)
    w, u = summary["whole"], summary["unit"]
    semantic = summary["semantic_review"]
    technical_pass = (u["accounting_rate"] == u["call_reference_rate"] == u["structure_success_rate"] == 1
                      and not u["confirmed_truncations"] and not u["unknown_stop_reasons"]
                      and summary["maximum_output_reduction"] is not None and summary["maximum_output_reduction"] >= .5)
    accepted = False
    if isinstance(semantic, dict):
        s = semantic["unit"]
        accepted = (technical_pass and s["checkpoint_rate"] >= .95 and s["checkpoint_rate"] >= semantic["whole"]["checkpoint_rate"]
                    and s["critical_errors"] == s["unsupported_inferences"] == s["missing_required_gaps"] == 0 and semantic["stable"])
    automated_failure = len(calls) == len(plan["schedule"]) and not technical_pass
    summary["automated_gate_passed"] = technical_pass
    summary["report_implementation_sha256"] = digest(Path(__file__).read_bytes())
    summary["decision"] = ("supports_further_trial" if accepted else
                           "not_accepted" if isinstance(semantic, dict) else
                           "not_accepted_pending_human_review" if automated_failure else "pending_human_review")
    destination.mkdir(parents=True, exist_ok=False)
    write_new(destination / "metrics.json", summary)
    differences = structural_differences(plan, calls)
    write_new(destination / "structural-differences.json", differences)
    diagnostics = ["# 自动确认的结构差异", "", "仅列结构失败与同轮另一组解释；语义差异及其判断仍需人工盲审。", ""]
    for d in differences:
        diagnostics.extend([f"## {d['unit_id']}，第 {d['repeat']} 轮", "",
                            f"失败组：{d['failed_arm']}；请求：{d['call_id']}；对照请求：{d['counterpart_call_id']}。",
                            f"程序检查：{'；'.join(d['errors'])}。", ""])
        for evidence in d["source_evidence"]:
            diagnostics.append(f"原文（{evidence['source_id']}）：{evidence['quote']}")
        for label, value in (("失败组解释", d["interpretation"]), ("另一组解释", d["counterpart_interpretation"])):
            diagnostics.extend(["", f"{label}："])
            if value:
                diagnostics.extend(["```json", json.dumps(value, ensure_ascii=False, indent=2), "```"])
            else:
                diagnostics.append("无唯一可解析的单位结果。原始响应保留在 calls/ 对应请求文件中。")
        diagnostics.extend(["", "未记账调用：" + ", ".join(f"{n['id']} ({n.get('name')})" for n in d["missing_call_nodes"]),
                            "无效调用 ID：" + ", ".join(d["unexpected_call_ids"]),
                            "重复调用 ID：" + ", ".join(d["duplicated_call_ids"]), d["judgment"], ""])
    (destination / "structural-differences.md").write_text("\n".join(diagnostics)+"\n", encoding="utf-8")
    lines = ["# S3 逐单位解释对照实验", "",
             "结论：支持继续试验逐单位解释；不代表整个 S3 验收。" if accepted else
             "结论：本轮已未满足自动验收条件，不能判定通过；人工语义复核仍待完成。" if automated_failure and not review else
             "结论：尚不能判定支持继续采用逐单位解释；人工语义复核未完成。" if not review else "结论：本轮未满足全部验收条件。",
             "", "固定 12/84 条要求，两组各三轮，共计划 39 次请求。无修复、无重试；输入和检查表在运行前冻结。", "",
             "| 指标 | 整体组 | 逐单位组 |", "|---|---:|---:|"]
    for label, field in (("已记录请求 / 计划", "attempted_calls"), ("完成响应", "completed_responses"),
                         ("完整单位（各应 36）", "complete_units"), ("要求记账率", "accounting_rate"),
                         ("调用覆盖及引用有效率（按完整单位）", "call_reference_rate"),
                         ("首轮结构成功率", "structure_success_rate"), ("确认截断", "confirmed_truncations"),
                         ("停止原因未知", "unknown_stop_reasons"), ("网络失败", "network_failures"), ("全部接口失败", "backend_errors"),
                         ("最大响应字符", "output_max_characters"), ("响应字符中位数", "output_median_characters"),
                         ("总输入字符（含每次提示词）", "total_input_characters"), ("总输出字符", "total_output_characters"),
                         ("请求耗时（秒）", "request_seconds")):
        lines.append(f"| {label} | {w[field]} | {u[field]} |")
    for token in ("prompt_tokens", "completion_tokens", "total_tokens"):
        lines.append(f"| API {token}（合计；有统计的请求数） | {w['tokens'][token]} | {u['tokens'][token]} |")
    reduction = summary["maximum_output_reduction"]
    lines.extend(["", f"最大响应长度下降：{reduction:.1%}。" if reduction is not None else
                  "长度验收不可判定：存在缺失、结构失败、截断、异常停止或停止原因未知，不能据此宣称优化达标。",
                  "字符统计包含所有已返回的无效响应；无响应的接口错误长度未知，不记作零。API token 与字符数分别统计，不推算费用节省。",
                  "网络失败单列，缺失输出影响记账及语义检查点分母，不自动计为语义错误。", "",
                  "自动确认的结构差异及原文、同轮两组解释见 [结构差异](structural-differences.md)。实质性语义差异与稳定性待复核：blind-review 中提供每单位六份匿名解释和冻结原文。人工复核前不以自动文本差异判定语义错误。", "",
                  "运行前识别的必要上下文缺口（需复核各输出是否正确保留）："])
    for r in plan["rubric"]["units"]:
        for gap in r["required_gaps"]:
            lines.append(f"- `{r['id']}`：{gap}")
    if review:
        write_new(destination / "completed-review.json", review)
        lines.extend(["", f"人工复核者：{review['reviewer']}。检查点评分：`metrics.json`。"])
        for comparison in review["comparisons"]:
            for diff in comparison["differences"]:
                labels = {sid: key[sid] for sid in diff["sample_ids"]}
                lines.extend(["", f"单位 {comparison['unit_id']}：", f"原文：{diff['source_quote']}",
                              f"对照身份：{encode(labels)}", f"解释：{encode(diff['explanations'])}", f"判断：{diff['judgment']}"])
    lines.extend(["", "后续：完成人工盲审后再决定是否扩大到 84 条。必要上下文不足则先调整上下文，不稳定则先澄清解释标准；本轮未修改正式 S3 或组合内核。",
                  "阈值是工程验收标准，不是统计显著性结论。抽样参数由同一接口的服务端默认值决定；未声明固定 seed 或确定性。"])
    (destination / "report.md").write_text("\n".join(lines)+"\n", encoding="utf-8")
    return summary
