"""
Contract validator for Duckomo telemetry lines.

Checks lines against docs/DATA_CONTRACT.md without Spark, so QA and UAT can run it on a
plain GitHub runner:

* native mode (default): each line is what `robotctl monitor --json` prints, a JSON-RPC 2.0
  `robot.state` notification (section 1 of the contract)
* envelope mode (--envelopes): each line is an edge publisher envelope v1 with the native
  frame inside, which is exactly what Bronze stores (section 2)

Every problem is sorted into one of two buckets:

* quality issues: the faults the contract expects real hardware to produce and the
  pipeline to flag (`unparseable`, `imu_missing`, `servo_temp_out_of_range`, ...). The
  codes match the Quality rules table and streaming/normalize.py.
* contract violations: anything else, meaning the producer broke the shape of the contract.

Usage:
    python simulator/duck_simulator.py --seed 42 --count 600 --no-realtime > frames.jsonl
    python qa/frame_contract.py frames.jsonl --max-violations 0
    python qa/frame_contract.py bronze.jsonl --envelopes --report report.json --require-faults
"""

import argparse
import json
import sys
from collections import Counter
from datetime import datetime

NUM_JOINTS = 15
MAX_VALID_TEMP_C = 150.0  # same threshold as streaming/normalize.py

# Quality rule codes that can be decided from the frame alone. `late_arrival` also exists in
# the contract but needs the Kafka timestamp, so it is only computed in Silver.
QUALITY_ISSUES = (
    "unparseable",
    "unexpected_method",
    "imu_missing",
    "servo_temp_out_of_range",
    "joint_count_mismatch",
)

# Native params keys from the contract. The contract notes that these three can be absent in
# some runtime modes, and `imu` absence is the `imu_missing` quality issue.
REQUIRED_PARAMS = ("t", "t_ns", "move", "head", "policy", "safety", "loop", "joints", "targets", "odom")
OPTIONAL_PARAMS = ("velocities", "currents_ma", "servo_status", "imu")
PER_JOINT_ARRAYS = ("targets", "velocities", "currents_ma", "servo_status")
SERVO_FIELDS = ("raw", "load_percent", "voltage", "temperature", "packet_status", "register_status", "moving")
ENVELOPE_FIELDS = ("envelope_version", "device_id", "seq", "captured_at", "source")


def _is_num(v):
    return isinstance(v, int | float) and not isinstance(v, bool)


def _num_list(v, length=None):
    return isinstance(v, list) and all(_is_num(x) for x in v) and (length is None or len(v) == length)


def check_frame(msg):
    """Check one parsed native message. Returns (quality_issues, violations)."""
    quality, violations = [], []
    if not isinstance(msg, dict):
        return ["unparseable"], ["frame_not_object"]
    if msg.get("jsonrpc") != "2.0":
        violations.append("jsonrpc_not_2.0")
    if "id" in msg:
        violations.append("notification_has_id")
    if msg.get("method") != "robot.state":
        quality.append("unexpected_method")
    p = msg.get("params")
    if not isinstance(p, dict):
        return quality + ["unparseable"], violations + ["params_not_object"]

    for key in REQUIRED_PARAMS:
        if key not in p:
            violations.append(f"missing:{key}")
    if not isinstance(p.get("t_ns"), int) or isinstance(p.get("t_ns"), bool):
        quality.append("unparseable")  # no robot clock, same rule as the normalizer
    if "t" in p and not _is_num(p["t"]):
        violations.append("type:t")
    if "policy" in p and not isinstance(p["policy"], str):
        violations.append("type:policy")

    move = p.get("move")
    if "move" in p and not (
        isinstance(move, dict) and _num_list(move.get("requested"), 3) and _num_list(move.get("applied"), 3)
    ):
        violations.append("shape:move")
    if "head" in p and not _num_list(p["head"], 4):
        violations.append("shape:head")
    safety = p.get("safety")
    if "safety" in p and not (
        isinstance(safety, dict)
        and isinstance(safety.get("fallen"), bool)
        and isinstance(safety.get("limp"), bool)
        and _num_list(safety.get("gravity"), 3)
    ):
        violations.append("shape:safety")
    loop = p.get("loop")
    if "loop" in p and not (isinstance(loop, dict) and _is_num(loop.get("hz")) and isinstance(loop.get("missed"), int)):
        violations.append("shape:loop")
    odom = p.get("odom")
    if "odom" in p and not (isinstance(odom, dict) and _num_list(odom.get("position"), 3) and _is_num(odom.get("yaw"))):
        violations.append("shape:odom")

    joints = p.get("joints")
    if "joints" in p:
        if not _num_list(joints):
            violations.append("type:joints")
        elif len(joints) != NUM_JOINTS:
            quality.append("joint_count_mismatch")
        n = len(joints) if isinstance(joints, list) else NUM_JOINTS
        for key in PER_JOINT_ARRAYS:
            if key in p and (not isinstance(p[key], list) or len(p[key]) != n):
                violations.append(f"length:{key}")
        for key in ("targets", "velocities", "currents_ma"):
            if key in p and isinstance(p[key], list) and not _num_list(p[key]):
                violations.append(f"type:{key}")

    servos = p.get("servo_status")
    if isinstance(servos, list):
        if any(not isinstance(s, dict) or set(s) != set(SERVO_FIELDS) for s in servos):
            violations.append("shape:servo_status")
        temps = [s.get("temperature") for s in servos if isinstance(s, dict)]
        if any(_is_num(t) and t >= MAX_VALID_TEMP_C for t in temps):
            quality.append("servo_temp_out_of_range")

    imu = p.get("imu")
    if imu is None:
        quality.append("imu_missing")
    elif not (isinstance(imu, dict) and _num_list(imu.get("gyro"), 3) and _num_list(imu.get("quat"), 4)):
        violations.append("shape:imu")

    return _dedupe(quality), _dedupe(violations)


def check_envelope(env):
    """Check one parsed envelope v1 and the native frame inside it."""
    violations = []
    if not isinstance(env, dict):
        return ["unparseable"], ["envelope_not_object"]
    for key in ENVELOPE_FIELDS:
        if key not in env:
            violations.append(f"envelope_missing:{key}")
    if env.get("envelope_version") != "1":
        violations.append("envelope_version")
    if not isinstance(env.get("seq"), int) or isinstance(env.get("seq"), bool):
        violations.append("envelope_type:seq")
    captured = env.get("captured_at")
    try:
        if not (isinstance(captured, str) and captured.endswith("Z")):
            raise ValueError
        datetime.fromisoformat(captured.replace("Z", "+00:00"))
    except ValueError:
        violations.append("envelope_type:captured_at")
    has_payload, has_raw = "payload" in env, "payload_raw" in env
    if has_payload == has_raw:
        violations.append("envelope_payload_xor_raw")
    if has_raw:
        return ["unparseable"], _dedupe(violations)
    quality, frame_violations = check_frame(env.get("payload"))
    return quality, _dedupe(violations + frame_violations)


def _dedupe(items):
    return list(dict.fromkeys(items))


def summarize(lines, envelopes=False, max_examples=5):
    """Validate an iterable of lines and return a JSON serialisable summary."""
    total = 0
    quality, violations = Counter(), Counter()
    frames_with_quality = frames_with_violations = duplicates = seq_gaps = clean = 0
    seen_t_ns, examples = set(), []
    last_seq = None
    for raw in lines:
        line = raw.rstrip("\n")
        if not line.strip():
            continue
        total += 1
        try:
            obj = json.loads(line)
        except ValueError:
            q, v = ["unparseable"], []
            obj = None
        else:
            q, v = check_envelope(obj) if envelopes else check_frame(obj)
        if envelopes and isinstance(obj, dict) and isinstance(obj.get("seq"), int):
            if last_seq is not None and obj["seq"] != last_seq + 1:
                seq_gaps += 1
            last_seq = obj["seq"]
        frame = obj.get("payload") if envelopes and isinstance(obj, dict) else obj
        params = frame.get("params") if isinstance(frame, dict) else None
        t_ns = params.get("t_ns") if isinstance(params, dict) else None
        if t_ns is not None:
            if t_ns in seen_t_ns:
                duplicates += 1
            seen_t_ns.add(t_ns)
        quality.update(q)
        violations.update(v)
        frames_with_quality += bool(q)
        frames_with_violations += bool(v)
        clean += not (q or v)
        if v and len(examples) < max_examples:
            examples.append({"line": total, "violations": v, "text": line[:200]})
    return {
        "mode": "envelope" if envelopes else "native",
        "lines": total,
        "clean_frames": clean,
        "frames_with_quality_issues": frames_with_quality,
        "frames_with_violations": frames_with_violations,
        "duplicate_frames": duplicates,
        "seq_gaps": seq_gaps,
        "quality_issues": dict(sorted(quality.items())),
        "contract_violations": dict(sorted(violations.items())),
        "violation_examples": examples,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description="Validate robot.state lines or Bronze envelopes against the data contract")
    ap.add_argument("path", nargs="?", default="-", help="JSON lines file, or - for stdin")
    ap.add_argument("--envelopes", action="store_true", help="lines are edge publisher envelopes (Bronze)")
    ap.add_argument("--max-violations", type=int, default=0, help="fail when more frames than this break the contract")
    ap.add_argument("--require-faults", action="store_true", help="fail when no quality issue was detected at all")
    ap.add_argument("--expect-lines", type=int, default=None, help="fail unless exactly this many lines were read")
    ap.add_argument("--report", default=None, help="write the summary as JSON to this path")
    args = ap.parse_args(argv)

    if args.path == "-":
        summary = summarize(sys.stdin, envelopes=args.envelopes)
    else:
        with open(args.path, encoding="utf-8") as f:
            summary = summarize(f, envelopes=args.envelopes)
    text = json.dumps(summary, indent=2)
    print(text)
    if args.report:
        with open(args.report, "w", encoding="utf-8") as f:
            f.write(text + "\n")

    failures = []
    if summary["frames_with_violations"] > args.max_violations:
        failures.append(
            f"{summary['frames_with_violations']} frames break the contract (allowed {args.max_violations})"
        )
    if args.require_faults and not summary["quality_issues"]:
        failures.append("no quality issue detected, expected injected faults")
    if args.expect_lines is not None and summary["lines"] != args.expect_lines:
        failures.append(f"read {summary['lines']} lines, expected {args.expect_lines}")
    for msg in failures:
        sys.stderr.write(f"[contract] FAIL: {msg}\n")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
