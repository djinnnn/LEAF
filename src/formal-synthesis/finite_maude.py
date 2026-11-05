"""Deterministic S4 backend for the finite S3 transition relation.

Each rewrite edge is mapped back to its operation and S2 source. This backend
checks the closed finite abstraction, not an unbounded DNS/QUIC implementation.
"""
from __future__ import annotations

from pathlib import Path
import re
import subprocess
from executable_contracts import sha


def emit(ir, graph):
    if not ir["transition_ready"] or not graph["complete"]:
        raise ValueError("S4 requires a ready interpretation and exhaustive finite exploration")
    if graph["executable_ir_sha256"] != sha(ir):
        raise ValueError("finite transition graph belongs to a different executable interpretation")
    lines = [
        "load model-checker.maude",
        "mod S3-FINITE is",
        "  protecting NAT .",
        "  including SATISFACTION .",
        "  sort Config .",
        "  subsort Config < State .",
        "  op cfg : Nat -> Config [ctor] .",
        "  op safe : -> Prop .",
    ]
    active = graph["activated_obligations"]
    safety = [r for r in ir["semantic_constraints"] if r["kind"] != "trace"]
    for i, _ in enumerate(safety):
        lines.append(f"  op holds{i} : -> Prop .")
    for i, _ in enumerate(active):
        lines.append(f"  ops pending{i} fulfilled{i} : -> Prop .")
    for i, state in enumerate(graph["states"]):
        lines.append(f"  eq cfg({i}) |= safe = {'false' if state['violations'] else 'true'} .")
        for j, constraint in enumerate(safety):
            lines.append(f"  eq cfg({i}) |= holds{j} = {str(constraint['id'] not in state['violations']).lower()} .")
        duties = {d["id"]: d["status"] for d in state["obligations"]}
        for j, identifier in enumerate(active):
            for prop, status in (("pending", "pending"), ("fulfilled", "fulfilled")):
                lines.append(f"  eq cfg({i}) |= {prop}{j} = {str(duties[identifier] == status).lower()} .")
    edge_map = {}
    for i, edge in enumerate(graph["edges"]):
        label = f"edge{i}"
        lines.append(f"  rl [{label}] : cfg({edge['from']}) => cfg({edge['to']}) .")
        edge_map[label] = edge
    lines += ["endm", "mod S3-CHECK is", "  protecting S3-FINITE .",
              "  including MODEL-CHECKER .", "endm"]
    checks = [{"id": "safety", "formula": "[] safe", "sources": [r["source"] for r in safety]}]
    for i, row in enumerate(safety):
        checks.append({"id": row["id"], "formula": f"[] holds{i}", "sources": [row["source"]],
                       "substitution": row["substitution"], "kind": row["kind"]})
    by_id = {d["id"]: d for d in ir["obligations"]}
    for i, identifier in enumerate(active):
        checks.append({"id": identifier, "formula": f"[] (pending{i} -> <> fulfilled{i})",
                       "sources": [by_id[identifier]["source"]]})
    for check in checks:
        lines.append(f"red in S3-CHECK : modelCheck(cfg(0), {check['formula']}) .")
    lines.append("quit")
    return "\n".join(lines) + "\n", {"checks": checks, "edges": edge_map}


def verify(module_path, mapping, *, executable="maude", timeout=60):
    try:
        process = subprocess.run(
            [executable, "-no-banner", "-no-advise", "-no-wrap", str(Path(module_path).resolve())],
            input="", text=True, capture_output=True, timeout=timeout, check=False)
    except FileNotFoundError:
        return {"status": "unavailable", "checks": [], "reason": "Maude executable not found"}
    except subprocess.TimeoutExpired:
        return {"status": "timeout", "checks": [], "reason": "Maude time budget exceeded"}
    raw = process.stdout + "\n" + process.stderr
    results = re.findall(r"result (?:Bool|ModelCheckResult):\s*(.*?)(?=\n(?:=+|Maude>|Bye\.)|\Z)",
                         process.stdout, flags=re.S)
    if (process.returncode != 0 or re.search(r"\b(?:Warning|Error|Advisory):", raw)
            or len(results) != len(mapping["checks"])):
        return {"status": "tool_error", "checks": [], "stdout": process.stdout,
                "stderr": process.stderr, "returncode": process.returncode}
    checks = []
    for specification, answer in zip(mapping["checks"], results):
        answer = answer.strip()
        if answer != "true" and not answer.startswith("counterexample("):
            return {"status": "tool_error", "checks": [], "stdout": process.stdout,
                    "stderr": process.stderr, "reason": "Unrecognized model checker answer"}
        labels = re.findall(r"\bedge\d+\b", answer)
        checks.append({**specification, "status": "pass" if answer == "true" else "counterexample",
                       "raw_result": answer, "trace": [mapping["edges"][k] for k in labels]})
    return {"status": "verified" if all(c["status"] == "pass" for c in checks) else "counterexample",
            "checks": checks, "stdout": process.stdout, "stderr": process.stderr,
            "boundary": "LTL results for the supplied finite model under its explicit assumptions."}
