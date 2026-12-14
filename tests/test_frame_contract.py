"""Schema validator tests: qa/frame_contract.py must agree with docs/DATA_CONTRACT.md and catch every fault."""

import copy
import json
import os
import re
import sys

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, os.path.join(ROOT, "simulator"))
sys.path.insert(0, os.path.join(ROOT, "edge"))
sys.path.insert(0, os.path.join(ROOT, "qa"))

from duck_simulator import WonderDuckSim  # noqa: E402
from edge_publisher import make_envelope  # noqa: E402
from frame_contract import (  # noqa: E402
    OPTIONAL_PARAMS,
    QUALITY_ISSUES,
    REQUIRED_PARAMS,
    SERVO_FIELDS,
    check_envelope,
    check_frame,
    main,
    summarize,
)

with open(os.path.join(ROOT, "docs", "DATA_CONTRACT.md"), encoding="utf-8") as f:
    CONTRACT = f.read()


def clean_frame(seed=1):
    return WonderDuckSim(seed=seed, fault_rate=0.0).frame(0.1)


# ---------------------------------------------------------------- validator matches the document
def test_param_keys_match_contract_document():
    native_block = CONTRACT.split("```json", 1)[1].split("```", 1)[0]
    params_part = native_block.split('"params": {', 1)[1]
    keys = set(re.findall(r'"(\w+)":', params_part))
    nested = {"requested", "applied", "fallen", "limp", "gravity", "gain", "hz", "missed", "position", "yaw"}
    nested |= {"gyro", "quat"}
    assert keys - nested == set(REQUIRED_PARAMS) | set(OPTIONAL_PARAMS)


def test_servo_fields_match_contract_document():
    servo_line = next(line for line in CONTRACT.splitlines() if '"servo_status": [15 x' in line)
    assert set(re.findall(r'"(\w+)"', servo_line.split("{", 1)[1])) == set(SERVO_FIELDS)


def test_quality_codes_match_contract_document():
    rules = CONTRACT.split("## Quality rules", 1)[1].split("##", 1)[0]
    documented = set(re.findall(r"^\| `(\w+)` \|", rules, flags=re.M))
    # late_arrival needs the Kafka timestamp, so only Silver can compute it
    assert documented == set(QUALITY_ISSUES) | {"late_arrival"}


# ---------------------------------------------------------------- clean frames pass
def test_clean_simulator_frames_have_no_issues():
    sim = WonderDuckSim(seed=11, fault_rate=0.0)
    for _ in range(300):
        assert check_frame(sim.frame(0.1)) == ([], [])


def test_optional_blocks_may_be_absent():
    frame = clean_frame()
    for key in ("servo_status", "velocities", "currents_ma"):
        del frame["params"][key]
    assert check_frame(frame) == ([], [])


# ---------------------------------------------------------------- each fault lands in the right bucket
def test_missing_imu_is_a_quality_issue():
    frame = clean_frame()
    del frame["params"]["imu"]
    assert check_frame(frame) == (["imu_missing"], [])


def test_impossible_temperature_is_a_quality_issue():
    frame = clean_frame()
    frame["params"]["servo_status"][3]["temperature"] = 255
    assert check_frame(frame) == (["servo_temp_out_of_range"], [])


def test_wrong_method_is_a_quality_issue():
    frame = clean_frame()
    frame["method"] = "robot.log"
    assert check_frame(frame) == (["unexpected_method"], [])


def test_short_joint_array_is_joint_count_mismatch():
    frame = clean_frame()
    for key in ("joints", "targets", "velocities", "currents_ma", "servo_status"):
        frame["params"][key] = frame["params"][key][:14]
    assert check_frame(frame) == (["joint_count_mismatch"], [])


def test_missing_robot_clock_is_unparseable():
    frame = clean_frame()
    del frame["params"]["t_ns"]
    quality, violations = check_frame(frame)
    assert "unparseable" in quality and "missing:t_ns" in violations


def test_shape_breaks_are_contract_violations():
    base = clean_frame()
    cases = {
        "shape:head": lambda p: p.update(head=[0.0, 0.0, 0.0]),
        "shape:imu": lambda p: p["imu"].update(quat=[1.0, 0.0, 0.0]),
        "shape:servo_status": lambda p: p["servo_status"][0].pop("moving"),
        "length:targets": lambda p: p["targets"].pop(),
        "missing:odom": lambda p: p.pop("odom"),
        "shape:safety": lambda p: p["safety"].update(fallen="no"),
    }
    for code, mutate in cases.items():
        frame = copy.deepcopy(base)
        mutate(frame["params"])
        assert code in check_frame(frame)[1], code


def test_notification_must_not_carry_an_id():
    frame = clean_frame()
    frame["id"] = 1
    assert check_frame(frame)[1] == ["notification_has_id"]


# ---------------------------------------------------------------- envelopes (Bronze)
def test_envelope_of_clean_frame_passes():
    env = make_envelope(json.dumps(clean_frame()), "duck-01", 1, source="duck_simulator")
    assert check_envelope(env) == ([], [])


def test_envelope_with_payload_raw_is_unparseable_not_a_violation():
    env = make_envelope('{"jsonrpc":"2.0","met', "duck-01", 1)
    assert check_envelope(env) == (["unparseable"], [])


def test_broken_envelope_is_a_violation():
    env = make_envelope(json.dumps(clean_frame()), "duck-01", 1)
    env["envelope_version"] = "2"
    env["captured_at"] = "yesterday"
    _, violations = check_envelope(env)
    assert {"envelope_version", "envelope_type:captured_at"} <= set(violations)


# ---------------------------------------------------------------- summary and CLI
def test_summary_counts_injected_faults_without_violations():
    sim = WonderDuckSim(seed=5, fault_rate=0.02)
    lines = [line for _ in range(5000) for line in sim.lines(0.1)]
    summary = summarize(lines)
    assert summary["frames_with_violations"] == 0
    assert set(summary["quality_issues"]) == {"unparseable", "imu_missing", "servo_temp_out_of_range"}
    assert summary["duplicate_frames"] > 0
    assert summary["lines"] == len(lines)


def test_cli_fails_on_violations_and_missing_faults(tmp_path):
    good = tmp_path / "good.jsonl"
    good.write_text(json.dumps(clean_frame()) + "\n", encoding="utf-8")
    assert main([str(good)]) == 0
    assert main([str(good), "--require-faults"]) == 1
    assert main([str(good), "--expect-lines", "2"]) == 1

    bad_frame = clean_frame()
    bad_frame["params"]["head"] = []
    bad = tmp_path / "bad.jsonl"
    bad.write_text(json.dumps(bad_frame) + "\n", encoding="utf-8")
    report = tmp_path / "report.json"
    assert main([str(bad), "--report", str(report)]) == 1
    assert json.loads(report.read_text(encoding="utf-8"))["contract_violations"] == {"shape:head": 1}
