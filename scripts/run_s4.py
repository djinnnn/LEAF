#!/usr/bin/env python3
"""Verify a saved s3-model/v1 scenario or validate a historical finite IR."""
import argparse
import json
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
for folder in ("src/s3", "src/formal-synthesis"):
    sys.path.insert(0, str(ROOT / folder))

from input_validation import InputIssue, read_ir, validate_input, digest, BOUNDARY


def output_path(path, run_kind):
    path = path.resolve()
    if run_kind == "test":
        if not path.is_relative_to(Path(tempfile.gettempdir()).resolve()):
            raise ValueError("test outputs must be in a temporary directory")
    else:
        category = "development" if run_kind == "development" else "experiments"
        base = ROOT / "artifacts" / category
        if not path.is_relative_to(base):
            raise ValueError(f"{run_kind} outputs must be under {base}")
        parts = path.relative_to(base).parts
        if len(parts) != 2 or parts[-1] != "s4":
            raise ValueError("output layout must be artifacts/<category>/<run-id>/s4")
    if path.exists():
        raise ValueError("output directory must not exist")
    return path


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("s3_ir", type=Path, help="Saved S3 composition.json; no transition graph needed")
    parser.add_argument("--run-kind", choices=("test", "development", "experiment"))
    parser.add_argument("--scenario-file", type=Path, help="Concrete s4-scenario/v1 for a saved s3-model/v1")
    parser.add_argument("--maude", default="maude")
    parser.add_argument("--timeout", type=int, default=60)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--expected-sha256", help="Optional expected SHA-256 of the exact input file bytes")
    args = parser.parse_args(argv)
    if args.scenario_file:
        from model_checks import verify_saved
        output = args.output_dir
        if output.exists():
            parser.error("output directory already exists")
        output.mkdir(parents=True)
        try:
            raw = args.s3_ir.read_bytes()
            if args.expected_sha256 and digest(raw) != args.expected_sha256:
                raise ValueError("input differs from expected snapshot")
            if args.timeout <= 0:
                raise ValueError("timeout must be positive")
            scenario = args.scenario_file.read_bytes()
            report = verify_saved(json.loads(raw), json.loads(scenario), output,
                                  maude=args.maude, timeout=args.timeout)
            report.update(model_sha256=digest(raw), scenario_sha256=digest(scenario))
        except (ValueError, OSError, KeyError, IndexError, TypeError, RecursionError) as exc:
            report = {"status": "blocked", "reason": str(exc)}
        (output / "verification.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        print(json.dumps({"status": report["status"], "report": str(output / "verification.json")}))
        return int(report["status"] != "executed")
    if not args.run_kind:
        parser.error("s3-model/v1 requires --scenario-file; historical input validation requires --run-kind")
    try:
        output = output_path(args.output_dir, args.run_kind)
    except ValueError as exc:
        parser.error(str(exc))
    output.mkdir(parents=True, exist_ok=False)
    try:
        ir, file_hash = read_ir(args.s3_ir)
        if args.expected_sha256 and args.expected_sha256 != file_hash:
            raise InputIssue("/", "Input file differs from the expected snapshot", "snapshot_mismatch")
        report = validate_input(ir)
        report["input_file_sha256"] = file_hash
    except (InputIssue, OSError, RecursionError) as exc:
        issue = exc.issue if isinstance(exc, InputIssue) else {
            "path": "/", "code": "input_read_error", "message": "Input file cannot be read or parsed",
            "return_to": "caller"}
        report = {"stage": "S4", "step": "input_check", "status": "blocked", "issues": [issue],
                  "generation_status": "not_requested", "boundary": BOUNDARY}
    report.update(run_kind=args.run_kind, input_path=str(args.s3_ir.resolve()),
                  implementation_sha256={str(p.relative_to(ROOT)): digest(p.read_bytes()) for p in (
                      Path(__file__).resolve(), ROOT / "src/formal-synthesis/input_validation.py",
                      ROOT / "src/s3/executable_contracts.py", ROOT / "src/s3/executable_composition.py",
                      ROOT / "src/s3/composition_checks.py", ROOT / "src/s3/structured_input.py",
                      ROOT / "src/s3/satisfaction_semantics.py")})
    report["exit_code"] = 0 if report["status"] == "input_validated" else 1
    with (output / "input-check.json").open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")
    lines = ["# S4 输入检查", "", f"状态：`{report['status']}`；类别：`{args.run_kind}`。", ""]
    if report["issues"]:
        for issue in report["issues"]:
            lines.append(f"- `{issue['path']}`：{issue['message']}（交由 {issue['return_to']} 处理）")
    else:
        summary = report["input_summary"]
        lines += [f"约束模式：`{summary['model_role']}`；范围：{len(summary['selected_units'])} 条 S3 要求。",
                  "", "| 项目 | 数量 |", "|---|---:|"]
        labels = {"objects": "对象", "initial_facts": "初始事实", "operations": "操作",
                  "obligations": "义务／约束上下文", "environment_events": "环境事件", "constraints": "约束"}
        lines += [f"| {labels[k]} | {v} |" for k, v in summary["counts"].items()]
        if summary["connectivity_gaps"]:
            lines += ["", f"保留 {len(summary['connectivity_gaps'])} 项非必需连接诊断，见 JSON 报告。"]
    lines += ["", "本次仅检查输入；未生成 Maude、枚举状态或验证协议性质。"]
    with (output / "input-check.md").open("x", encoding="utf-8") as stream:
        stream.write("\n".join(lines) + "\n")
    print(json.dumps({"status": report["status"], "report": str(output / "input-check.md")}, ensure_ascii=False))
    return report["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
