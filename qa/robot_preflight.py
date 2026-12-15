"""
First contact check for the real robot: is `robotctl monitor --json` what the pipeline expects?

Capture a minute of the robot's own output, then run this on the file (or pipe straight in):

    ssh <user>@<robot> 'timeout 60 robotctl monitor --json' > first_contact.jsonl
    python qa/robot_preflight.py first_contact.jsonl

It reuses the contract validator and adds what only a real robot can tell us:

* frame rate and robot clock behaviour (from t_ns)
* which optional blocks the runtime actually sends (servo_status, velocities, currents_ma, imu)
* params keys the data contract does not know about (a firmware difference to absorb in
  streaming/normalize.py, never downstream)
* plausible ranges: servo temperature, supply voltage, control loop rate

Exit code 0 means READY (no contract violations), 1 means the pipeline needs a change first.
The report is printed as Markdown and can be saved with --report.
"""

import argparse
import json
import os
import statistics
import sys

sys.path.insert(0, os.path.dirname(__file__))

from frame_contract import OPTIONAL_PARAMS, REQUIRED_PARAMS, summarize  # noqa: E402

KNOWN_PARAMS = set(REQUIRED_PARAMS) | set(OPTIONAL_PARAMS)
KNOWN_NESTED = {
    "move": {"requested", "applied", "limited_by"},
    "safety": {"fallen", "limp", "gravity", "gain"},
    "loop": {"hz", "missed"},
    "odom": {"position", "yaw"},
    "imu": {"gyro", "quat"},
}


def inspect(lines):
    """Collect robot specific facts from parsed frames."""
    t_ns, temps, volts, loop_hz = [], [], [], []
    present = dict.fromkeys(OPTIONAL_PARAMS, 0)
    unknown_params, unknown_nested = {}, {}
    frames = 0
    for raw in lines:
        try:
            msg = json.loads(raw)
            p = msg["params"]
        except (ValueError, KeyError, TypeError):
            continue
        if not isinstance(p, dict):
            continue
        frames += 1
        if isinstance(p.get("t_ns"), int):
            t_ns.append(p["t_ns"])
        for key in OPTIONAL_PARAMS:
            present[key] += key in p
        for key in p:
            if key not in KNOWN_PARAMS:
                unknown_params[key] = unknown_params.get(key, 0) + 1
        for block, known in KNOWN_NESTED.items():
            if isinstance(p.get(block), dict):
                for key in p[block]:
                    if key not in known:
                        name = f"{block}.{key}"
                        unknown_nested[name] = unknown_nested.get(name, 0) + 1
        for s in p.get("servo_status") or []:
            if isinstance(s, dict):
                if isinstance(s.get("temperature"), int | float):
                    temps.append(s["temperature"])
                if isinstance(s.get("voltage"), int | float):
                    volts.append(s["voltage"])
        if isinstance(p.get("loop"), dict) and isinstance(p["loop"].get("hz"), int | float):
            loop_hz.append(p["loop"]["hz"])

    steps = [b - a for a, b in zip(t_ns, t_ns[1:], strict=False)]
    return {
        "frames": frames,
        "duration_s": round((t_ns[-1] - t_ns[0]) / 1e9, 2) if len(t_ns) > 1 else 0.0,
        "frame_rate_hz": round(1e9 / statistics.median(steps), 2) if steps and statistics.median(steps) > 0 else None,
        "clock_backwards": sum(1 for s in steps if s < 0),
        "clock_repeats": sum(1 for s in steps if s == 0),
        "optional_blocks_present": {k: f"{v}/{frames}" for k, v in present.items()},
        "unknown_params": unknown_params,
        "unknown_nested": unknown_nested,
        "servo_temp_c": [min(temps), max(temps)] if temps else None,
        "supply_voltage_v": [min(volts), max(volts)] if volts else None,
        "loop_hz": [min(loop_hz), max(loop_hz)] if loop_hz else None,
    }


def verdict(contract, facts):
    """Return (ready, list of findings). Findings marked BLOCKER stop the pipeline."""
    findings = []
    if facts["frames"] == 0:
        findings.append("BLOCKER: no parseable robot.state frames; check the command and that the runtime is running")
    if contract["frames_with_violations"]:
        findings.append(
            f"BLOCKER: {contract['frames_with_violations']} frames break the data contract "
            f"({', '.join(contract['contract_violations'])}); adapt streaming/normalize.py and the contract first"
        )
    if facts["clock_backwards"]:
        findings.append(f"BLOCKER: robot clock went backwards {facts['clock_backwards']} times; dedupe relies on t_ns")
    if facts["unknown_params"] or facts["unknown_nested"]:
        names = sorted({*facts["unknown_params"], *facts["unknown_nested"]})
        findings.append(
            f"note: fields the contract does not list yet: {', '.join(names)}; "
            "Bronze keeps them, add any you want to Silver"
        )
    missing = [k for k, v in facts["optional_blocks_present"].items() if v.startswith("0/")]
    if missing and facts["frames"]:
        findings.append(f"note: optional blocks never sent: {', '.join(missing)}; servo health tiles need servo_status")
    if facts["clock_repeats"]:
        findings.append(f"note: {facts['clock_repeats']} repeated robot clock values; Silver drops them as duplicates")
    rate = facts["frame_rate_hz"]
    if rate is not None and not 1 <= rate <= 100:
        findings.append(f"note: frame rate {rate} Hz is unusual; the pipeline was sized for about 10 to 50 Hz")
    if facts["supply_voltage_v"] and facts["supply_voltage_v"][0] < 7.0:
        findings.append(
            "note: supply voltage went below 7.0 V; charge the battery before long walks (LOW_VOLTAGE alert)"
        )
    for code, count in contract["quality_issues"].items():
        findings.append(
            f"note: quality issue {code} on {count} frames; these stay in Bronze and Silver, excluded from Gold"
        )
    ready = not any(f.startswith("BLOCKER") for f in findings)
    return ready, findings


def render(source, contract, facts, ready, findings):
    lines = [
        "# Duckomo™ robot preflight",
        "",
        f"Source: `{source}`",
        "",
        f"Result: **{'READY' if ready else 'NOT READY'}**",
        "",
        "| Check | Value |",
        "|---|---|",
        f"| Lines read | {contract['lines']} |",
        f"| robot.state frames | {facts['frames']} |",
        f"| Duration on the robot clock | {facts['duration_s']} s |",
        f"| Frame rate | {facts['frame_rate_hz']} Hz |",
        f"| Contract violations | {contract['frames_with_violations']} |",
        f"| Frames with quality issues | {contract['frames_with_quality_issues']} |",
        f"| Repeated frames | {contract['duplicate_frames']} |",
        f"| Robot clock went backwards | {facts['clock_backwards']} |",
        f"| Servo temperature range | {facts['servo_temp_c']} °C |",
        f"| Supply voltage range | {facts['supply_voltage_v']} V |",
        f"| Control loop rate range | {facts['loop_hz']} Hz |",
    ]
    for key, value in facts["optional_blocks_present"].items():
        lines.append(f"| `{key}` present | {value} frames |")
    lines += ["", "Findings:", ""]
    lines += [f"* {f}" for f in findings] or ["* none, the robot speaks exactly what the pipeline expects"]
    if contract["violation_examples"]:
        lines += ["", "First contract violations:", ""]
        lines += [f"* line {e['line']}: {', '.join(e['violations'])}" for e in contract["violation_examples"]]
    return "\n".join(lines) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description="Check real robotctl monitor --json output before connecting the pipeline")
    ap.add_argument("path", nargs="?", default="-", help="captured JSON lines, or - for stdin")
    ap.add_argument("--report", default=None, help="also write the Markdown report here")
    args = ap.parse_args(argv)

    if args.path == "-":
        lines = sys.stdin.read().splitlines()
    else:
        with open(args.path, encoding="utf-8") as f:
            lines = f.read().splitlines()
    contract = summarize(lines)
    facts = inspect(lines)
    ready, findings = verdict(contract, facts)
    text = render(args.path, contract, facts, ready, findings)
    sys.stdout.write(text)
    if args.report:
        with open(args.report, "w", encoding="utf-8") as f:
            f.write(text)
    return 0 if ready else 1


if __name__ == "__main__":
    sys.exit(main())
