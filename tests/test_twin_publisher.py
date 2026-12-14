"""Twin publisher: rollout steps must become contract valid robot.state frames."""

import json
import math
import os
import subprocess
import sys

import pytest

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, os.path.join(ROOT, "twin"))
sys.path.insert(0, os.path.join(ROOT, "qa"))

from frame_contract import check_frame, summarize  # noqa: E402
from twin_publisher import (  # noqa: E402
    JOINT_NAMES,
    RolloutError,
    TwinFrames,
    main,
    parse_joint_order,
    roll_pitch_yaw,
)

TWIN = os.path.join(ROOT, "twin", "twin_publisher.py")
EDGE = os.path.join(ROOT, "edge", "edge_publisher.py")


def quat(roll, pitch, yaw):
    cr, sr = math.cos(roll / 2), math.sin(roll / 2)
    cp, sp = math.cos(pitch / 2), math.sin(pitch / 2)
    cy, sy = math.cos(yaw / 2), math.sin(yaw / 2)
    return [
        cr * cp * cy + sr * sp * sy,
        sr * cp * cy - cr * sp * sy,
        cr * sp * cy + sr * cp * sy,
        cr * cp * sy - sr * sp * cy,
    ]


def synthetic_rollout(steps=200, dt=0.02, fall_at=None):
    """A made up sine gait, standing in for a recorded MuJoCo walk."""
    out = []
    for i in range(steps):
        t = (i + 1) * dt
        phase = 2 * math.pi * 1.5 * t
        joints = [0.3 * math.sin(phase + j) for j in range(15)]
        fallen = fall_at is not None and i >= fall_at
        roll = 1.4 if fallen else 0.05 * math.sin(phase)
        out.append(
            {
                "t": round(t, 4),
                "joints": joints,
                "quat": quat(roll, 0.02, 0.1 * t),
                "gyro": [0.0, 0.0, 0.1],
                "fallen": fallen,
                "cmd": [0.12, 0.0, 0.1],
                "position": [0.12 * t, 0.0, 0.0],
            }
        )
    return out


def write_rollout(tmp_path, steps):
    path = tmp_path / "rollout.jsonl"
    path.write_text("".join(json.dumps(s) + "\n" for s in steps), encoding="utf-8")
    return path


def test_every_frame_meets_the_data_contract():
    twin = TwinFrames()
    for i, step in enumerate(synthetic_rollout(fall_at=150)):
        assert check_frame(twin.frame(step, i + 1)) == ([], [])


def test_frame_carries_the_rollout_values():
    step = synthetic_rollout(steps=1)[0]
    p = TwinFrames().frame(step)["params"]
    assert p["joints"] == [round(v, 4) for v in step["joints"]]
    assert p["head"] == [p["joints"][j] for j in (5, 6, 7, 8)]
    assert p["t_ns"] == 20_000_000 and p["move"]["applied"] == [0.12, 0.0, 0.1]
    roll, pitch, _ = roll_pitch_yaw(p["imu"]["quat"])
    assert math.isclose(roll, roll_pitch_yaw(step["quat"])[0], abs_tol=1e-4)
    assert math.isclose(p["safety"]["gravity"][0], -math.sin(pitch), abs_tol=1e-3)
    assert "servo_status" not in p and "currents_ma" not in p  # the simulation has no servo telemetry


def test_fall_flag_reaches_safety_block():
    twin = TwinFrames()
    frames = [twin.frame(s) for s in synthetic_rollout(steps=10, fall_at=5)]
    assert [f["params"]["safety"]["fallen"] for f in frames] == [False] * 5 + [True] * 5


def test_velocities_are_derived_when_missing():
    twin = TwinFrames()
    a, b = synthetic_rollout(steps=2)
    twin.frame(a)
    v = twin.frame(b)["params"]["velocities"]
    expected = [(y - x) / 0.02 for x, y in zip(a["joints"], b["joints"], strict=True)]
    assert all(math.isclose(got, want, abs_tol=1e-3) for got, want in zip(v, expected, strict=True))


def test_joint_order_maps_rollout_names_to_wire_order():
    rollout_order = list(reversed(JOINT_NAMES))
    order = parse_joint_order(",".join(rollout_order))
    step = synthetic_rollout(steps=1)[0]
    step["joints"] = [float(i) for i in range(15)]  # value i belongs to rollout_order[i]
    p = TwinFrames(joint_order=order).frame(step)["params"]
    assert p["joints"] == [float(rollout_order.index(name)) for name in JOINT_NAMES]
    with pytest.raises(RolloutError):
        parse_joint_order("left_knee,left_knee")


def test_bad_steps_are_rejected_with_the_line_number():
    twin = TwinFrames()
    good = synthetic_rollout(steps=2)
    with pytest.raises(RolloutError, match="line 7: 'joints'"):
        twin.frame({**good[0], "joints": [0.0] * 14}, 7)
    twin.frame(good[1], 1)
    with pytest.raises(RolloutError, match="must increase"):
        twin.frame(good[0], 2)


def test_loops_keep_the_robot_clock_moving_forward(tmp_path, capsys):
    path = write_rollout(tmp_path, synthetic_rollout(steps=50))
    assert main([str(path), "--no-realtime", "--loops", "3"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 150
    ts = [json.loads(line)["params"]["t_ns"] for line in lines]
    assert ts == sorted(ts) and len(set(ts)) == len(ts)


def test_cli_reports_bad_rollout(tmp_path, capsys):
    path = tmp_path / "bad.jsonl"
    path.write_text('{"t": 0.1}\n', encoding="utf-8")
    assert main([str(path), "--no-realtime"]) == 1
    assert "line 1" in capsys.readouterr().err


def test_twin_through_edge_publisher_lands_valid_bronze(tmp_path):
    path = write_rollout(tmp_path, synthetic_rollout(steps=300, fall_at=250))
    twin = subprocess.run([sys.executable, TWIN, str(path), "--no-realtime"], check=True, capture_output=True)
    edge = subprocess.run(
        [sys.executable, EDGE, "--sink", "stdout", "--source", "duck_twin"],
        input=twin.stdout,
        check=True,
        capture_output=True,
    )
    lines = edge.stdout.decode("utf-8").splitlines()
    summary = summarize(lines, envelopes=True)
    assert summary["lines"] == 300 and summary["clean_frames"] == 300
    assert json.loads(lines[0])["source"] == "duck_twin"
