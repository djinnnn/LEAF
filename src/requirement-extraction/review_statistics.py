"""复核实验的确定性统计；自动通过、可交付和参考标注一致不是同一指标。"""

from collections import Counter
import hashlib
import json


def candidate_sha256(units):
    """绑定完整候选版本，避免修正后的同名 SU 沿用修正前的标注。"""
    return hashlib.sha256(json.dumps(units, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":")).encode()).hexdigest()


def ratio(numerator, denominator):
    """保存分子、分母及 0～1 比例；无有效分母时不伪造 0% 或 100%。"""
    return {"numerator": numerator, "denominator": denominator,
            "value": numerator / denominator if denominator else None}


def summarize_reviews(rows):
    """按一次 anchor 候选复核计数，不把 API 重试或多 unit 当成独立样本。

    unresolved 是有效复核判断，但不是通过；failed/interrupted 不是语义拒绝。
    参考一致率只比较有标注且完成复核的行，同时单列覆盖率，防止失败被隐藏。
    pass/revise 的一致也不保证问题理由正确，更不是协议语义正确性的证明。
    """
    completed = [r for r in rows if r["status"] == "reviewed"]
    decisions = Counter(r["decision"] for r in completed)
    statuses = Counter(r["status"] for r in rows)
    labelled = [r for r in rows if r.get("reference_decision") is not None]
    compared = [r for r in completed if r.get("reference_decision") is not None]
    reference_pass = [r for r in compared if r["reference_decision"] == "pass"]
    reference_nonpass = [r for r in compared if r["reference_decision"] != "pass"]
    predicted_pass = [r for r in compared if r["decision"] == "pass"]
    true_pass = sum(r["decision"] == "pass" for r in reference_pass)
    false_pass = sum(r["decision"] == "pass" for r in reference_nonpass)
    false_reject = len(reference_pass) - true_pass
    return {
        "counting_unit": "anchor_candidate_review",
        "scheduled_reviews": len(rows), "completed_reviews": len(completed),
        "status_counts": dict(statuses),
        "decision_counts": {key: decisions[key] for key in ("pass", "revise", "unresolved")},
        "completion_rate": ratio(len(completed), len(rows)),
        "review_pass_rate": ratio(decisions["pass"], len(completed)),
        "pass_rate_over_scheduled": ratio(decisions["pass"], len(rows)),
        "eligible_rate": ratio(sum(r.get("eligible", False) for r in completed), len(completed)),
        "reference_labelled_reviews": len(labelled),
        "reference_compared_reviews": len(compared),
        "reference_coverage": ratio(len(compared), len(rows)),
        "reference_completion_rate": ratio(len(compared), len(labelled)),
        "reference_exact_agreement": ratio(sum(r["decision"] == r["reference_decision"]
                                               for r in compared), len(compared)),
        "reference_pass_precision": ratio(true_pass, len(predicted_pass)),
        "reference_false_accept_rate": ratio(false_pass, len(reference_nonpass)),
        "reference_false_reject_rate": ratio(false_reject, len(reference_pass)),
        "reference_confusion": {"true_pass": true_pass, "false_pass": false_pass,
                                "false_reject": false_reject,
                                "true_nonpass": len(reference_nonpass) - false_pass},
    }


def pipeline_review_rows(records):
    """由已有历史重新计算，续跑时不重复累加；未进入复核的提取失败不算复核失败。"""
    rows = []
    for record in records:
        for attempt in record.get("attempts", []):
            if "extraction" not in attempt or not (
                    "review" in attempt or attempt.get("stage") == "review"
                    or attempt.get("review_trace")):
                continue
            units = attempt["extraction"]["semantic_units"]
            decision = attempt.get("review", {}).get("decision")
            status = "reviewed" if decision else (
                record["status"] if record["status"] in ("failed", "interrupted") else "running")
            rows.append({"anchor_id": record["anchor_id"], "repeat": record.get("repeat", 1),
                         "attempt_index": attempt["index"], "candidate_sha256": candidate_sha256(units),
                         "status": status, "decision": decision, "reference_decision": None,
                         "eligible": bool(decision == "pass" and units
                                          and not any(u["issues"] for u in units))})
    return rows
