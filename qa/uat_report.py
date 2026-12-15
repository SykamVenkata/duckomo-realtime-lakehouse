"""
Build the UAT report from the contract check and the Spark Silver check.

Inputs are the JSON summaries written by qa/frame_contract.py (Bronze envelopes) and,
optionally, qa/bronze_to_silver_check.py. Output is a short Markdown report for a human
plus the same facts as JSON. The exit code is 1 when any gate fails, so the workflow run
turns red, but the report is always written first.

    python qa/uat_report.py --contract contract.json --silver silver.json \
        --frames 36000 --seed 2026 --fault-rate 0.01 --hz 10 --out-dir uat-report
"""

import argparse
import json
import os
import sys


def load(path):
    if not path or not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def gates(run, contract, silver, require_silver=False):
    """Return a list of (name, passed, detail)."""
    out = [
        (
            "Every simulated frame reached Bronze",
            contract["lines"] >= run["frames"],
            f"{contract['lines']} Bronze lines for {run['frames']} frames (repeats add lines)",
        ),
        (
            "No contract violations",
            contract["frames_with_violations"] == 0,
            f"{contract['frames_with_violations']} frames break the contract",
        ),
        (
            "Injected faults were detected",
            bool(contract["quality_issues"]) or run["fault_rate"] == 0,
            f"{contract['frames_with_quality_issues']} frames with quality issues",
        ),
        ("No sequence gaps at the edge", contract["seq_gaps"] == 0, f"{contract['seq_gaps']} gaps"),
    ]
    if silver is None and require_silver:
        out.append(("Spark Silver check ran", False, "no Spark summary found, see the Spark step log"))
    if silver is not None:
        out.append(
            (
                "Spark read every Bronze row",
                silver["bronze_rows"] == contract["lines"],
                f"{silver['bronze_rows']} Spark rows, {contract['lines']} validator lines",
            )
        )
        out.append(
            (
                "Normalizer and validator agree on invalid frames",
                silver["invalid_rows"] == contract["frames_with_quality_issues"] + contract["frames_with_violations"],
                f"normalizer {silver['invalid_rows']}, validator "
                f"{contract['frames_with_quality_issues'] + contract['frames_with_violations']}",
            )
        )
        if "walk_sessions" in silver:
            out.append(
                (
                    "Gold walk sessions built",
                    silver["walk_sessions"] > 0,
                    f"{silver['walk_sessions']} walks, {silver['walks_with_falls']} with a fall",
                )
            )
        out.append(
            (
                "Dedupe removed only repeated frames",
                silver["duplicates_removed"] == contract["duplicate_frames"],
                f"Silver dedupe removed {silver['duplicates_removed']}, Bronze has "
                f"{contract['duplicate_frames']} repeated frames; unparseable rows must all stay in Silver",
            )
        )
    return out


def render_markdown(run, contract, silver, results):
    passed = all(ok for _, ok, _ in results)
    lines = [
        "# Duckomo™ UAT report",
        "",
        f"Result: **{'PASS' if passed else 'FAIL'}**",
        "",
        "## Run",
        "",
        "| Setting | Value |",
        "|---|---|",
        f"| Frames simulated | {run['frames']} |",
        f"| Simulated duration | {run['frames'] / run['hz'] / 60:.1f} minutes at {run['hz']:g} Hz |",
        f"| Seed | {run['seed']} |",
        f"| Fault rate | {run['fault_rate']} |",
        f"| Git ref | {run.get('ref') or 'local'} |",
        "",
        "## Gates",
        "",
        "| Gate | Result | Detail |",
        "|---|---|---|",
    ]
    lines += [f"| {name} | {'pass' if ok else 'FAIL'} | {detail} |" for name, ok, detail in results]
    lines += [
        "",
        "## Bronze (contract validator)",
        "",
        "| Measure | Count |",
        "|---|---|",
        f"| Bronze lines | {contract['lines']} |",
        f"| Clean frames | {contract['clean_frames']} |",
        f"| Frames with quality issues (faults detected) | {contract['frames_with_quality_issues']} |",
        f"| Repeated frames | {contract['duplicate_frames']} |",
        f"| Contract violations | {contract['frames_with_violations']} |",
        "",
        "Faults detected by type:",
        "",
    ]
    lines += [f"* `{k}`: {v}" for k, v in contract["quality_issues"].items()] or ["* none"]
    if contract["contract_violations"]:
        lines += ["", "Contract violations by type:", ""]
        lines += [f"* `{k}`: {v}" for k, v in contract["contract_violations"].items()]
    if silver is not None:
        lines += [
            "",
            "## Silver (streaming/normalize.py in batch Spark)",
            "",
            "| Measure | Count |",
            "|---|---|",
            f"| Silver rows before dedupe | {silver['silver_rows_before_dedupe']} |",
            f"| Silver rows after dedupe on (device_id, robot_t_ns) | {silver['silver_rows']} |",
            f"| Duplicates removed | {silver['duplicates_removed']} |",
            f"| Valid rows before dedupe (reach Gold) | {silver['valid_rows']} |",
            f"| Invalid rows before dedupe (excluded from Gold) | {silver['invalid_rows']} |",
            f"| Servo reading rows | {silver['servo_reading_rows']} |",
            f"| Valid frames with fall flag | {silver['fall_frames']} |",
            f"| Valid frames above 65 °C | {silver['overheat_frames']} |",
            f"| Valid frames below 7.0 V | {silver['low_voltage_frames']} |",
        ]
        if "walk_sessions" in silver:
            lines += [
                f"| Walk sessions (gold.walk_sessions) | {silver['walk_sessions']} |",
                f"| Walks with a fall | {silver['walks_with_falls']} |",
                f"| Average and longest walk | {silver['avg_walk_duration_s']} s, {silver['max_walk_duration_s']} s |",
                f"| Total walk displacement | {silver['total_walk_displacement_m']} m |",
            ]
        lines += [
            "",
            "Quality flags set by the normalizer:",
            "",
        ]
        lines += [f"* `{k}`: {v}" for k, v in silver["dq_issues"].items()] or ["* none"]
    else:
        lines += ["", "Silver check skipped (no Spark summary)."]
    lines += ["", "Sign off with docs/UAT_CHECKLIST.md.", ""]
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Write the Duckomo UAT report")
    ap.add_argument("--contract", required=True, help="qa/frame_contract.py --report output for Bronze")
    ap.add_argument("--silver", default=None, help="qa/bronze_to_silver_check.py --out output")
    ap.add_argument("--require-silver", action="store_true", help="fail when the Spark summary is missing")
    ap.add_argument("--frames", type=int, required=True)
    ap.add_argument("--seed", type=int, required=True)
    ap.add_argument("--fault-rate", type=float, required=True)
    ap.add_argument("--hz", type=float, default=10.0)
    ap.add_argument("--ref", default=os.getenv("GITHUB_REF_NAME", ""))
    ap.add_argument("--out-dir", default="uat-report")
    args = ap.parse_args(argv)

    run = {"frames": args.frames, "seed": args.seed, "fault_rate": args.fault_rate, "hz": args.hz, "ref": args.ref}
    contract = load(args.contract)
    if contract is None:
        sys.stderr.write(f"[uat] contract summary not found: {args.contract}\n")
        return 1
    silver = load(args.silver)
    results = gates(run, contract, silver, require_silver=args.require_silver)
    passed = all(ok for _, ok, _ in results)

    os.makedirs(args.out_dir, exist_ok=True)
    markdown = render_markdown(run, contract, silver, results)
    with open(os.path.join(args.out_dir, "report.md"), "w", encoding="utf-8") as f:
        f.write(markdown)
    report = {
        "result": "pass" if passed else "fail",
        "run": run,
        "gates": [{"name": n, "passed": ok, "detail": d} for n, ok, d in results],
        "bronze": contract,
        "silver": silver,
    }
    with open(os.path.join(args.out_dir, "report.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)
        f.write("\n")
    print(markdown)
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
