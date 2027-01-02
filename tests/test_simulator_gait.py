"""Gait cycle tests: periodic leg pattern, legs in alternation, trunk motion that matches the IMU."""

import json
import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "simulator"))

from duck_simulator import (  # noqa: E402
    GAIT_RAMP_S,
    JOINT_NAMES,
    LEFT_LEG,
    RIGHT_LEG,
    STANCE_FRACTION,
    STRIDE_HZ,
    GaitCycle,
    WonderDuckSim,
    leg_pose,
)

KNEE = 3  # index of the knee inside one leg
DT = 1 / (STRIDE_HZ * 32)  # 48 Hz, close to the robot's 50 Hz loop and a whole number of frames per stride
PERIOD = 32  # frames per stride at DT


def held_sim(state, seed=3):
    """A simulator held in one state, so a test sees a clean walk or a clean stand."""
    sim = WonderDuckSim(seed=seed, fault_rate=0.0)
    sim.state = state
    sim._next_state = lambda: state
    return sim


def run(sim, n, dt=DT):
    return [sim.frame(dt)["params"] for _ in range(n)]


def roll_from_quat(q):
    w, x, y, z = q
    return math.atan2(2 * (w * x + y * z), 1 - 2 * (x * x + y * y))


def corr(a, b):
    ma, mb = sum(a) / len(a), sum(b) / len(b)
    cov = sum((x - ma) * (y - mb) for x, y in zip(a, b, strict=True))
    va = sum((x - ma) ** 2 for x in a)
    vb = sum((y - mb) ** 2 for y in b)
    return cov / math.sqrt(va * vb)


def test_leg_pose_is_continuous_at_phase_boundaries():
    eps = 1e-9
    for u in (STANCE_FRACTION,):
        before, after = leg_pose(u - eps), leg_pose(u + eps)
        assert all(math.isclose(a, b, abs_tol=1e-6) for a, b in zip(before, after, strict=True))
    start, end = leg_pose(0.0), leg_pose(1.0 - eps)
    assert all(math.isclose(a, b, abs_tol=1e-6) for a, b in zip(start, end, strict=True))


def test_knee_folds_most_in_swing():
    stance = max(leg_pose(i / 1000 * STANCE_FRACTION)[KNEE] for i in range(1000))
    swing = max(leg_pose(STANCE_FRACTION + i / 1000 * (1 - STANCE_FRACTION))[KNEE] for i in range(1000))
    assert swing > stance + 0.3


def test_pattern_repeats_every_stride():
    gait = GaitCycle()
    for _ in range(int(GAIT_RAMP_S / DT) + 1):
        gait.advance(DT, stepping=True)
    first = gait.leg_targets()
    for _ in range(PERIOD):
        gait.advance(DT, stepping=True)
    again = gait.leg_targets()
    assert all(math.isclose(a, b, abs_tol=1e-6) for a, b in zip(first, again, strict=True))


def test_legs_alternate_and_never_swing_together():
    gait = GaitCycle()
    gait.weight = 1.0
    left_hip, right_hip = [], []
    for i in range(200):
        gait.phase = i / 200
        targets = gait.leg_targets()
        left_hip.append(targets[2])
        right_hip.append(targets[7])
        left_swing = gait.phase >= STANCE_FRACTION
        right_swing = (gait.phase + 0.5) % 1.0 >= STANCE_FRACTION
        assert not (left_swing and right_swing)
    assert corr(left_hip, right_hip) < -0.9


def test_gait_blends_in_and_out_and_holds_phase_when_standing():
    gait = GaitCycle()
    gait.advance(DT, stepping=False)
    assert gait.weight == 0.0 and gait.phase == 0.0
    for _ in range(math.ceil(GAIT_RAMP_S / DT)):
        gait.advance(DT, stepping=True)
    assert gait.weight == 1.0
    for _ in range(math.ceil(GAIT_RAMP_S / DT)):
        gait.advance(DT, stepping=False)
    assert gait.weight == 0.0
    held = gait.phase
    gait.advance(DT, stepping=False)
    assert gait.phase == held
    gait.weight = 0.7
    gait.stop()
    assert gait.weight == 0.0 and gait.leg_targets() == [0.0] * 10


def test_walking_targets_follow_the_stride_and_alternate():
    params = run(held_sim("walking"), 400)[50:]  # skip the ramp in
    left_knee = [p["targets"][LEFT_LEG[KNEE]] for p in params]
    right_knee = [p["targets"][RIGHT_LEG[KNEE]] for p in params]
    period = PERIOD
    for i in range(len(left_knee) - period):
        assert math.isclose(left_knee[i], left_knee[i + period], abs_tol=0.002)
    # Each knee folds once per stride, half a stride after the other one.
    left_peak = max(range(PERIOD), key=lambda i: left_knee[i])
    right_peak = max(range(PERIOD), key=lambda i: right_knee[i])
    assert abs((right_peak - left_peak) % PERIOD - PERIOD // 2) <= 1
    # Measured joints track the targets.
    joints = [p["joints"][LEFT_LEG[KNEE]] for p in params]
    assert corr(joints, left_knee) > 0.95


def test_trunk_roll_and_gyro_match_the_gait():
    params = run(held_sim("walking"), 400)[50:]
    roll = [roll_from_quat(p["imu"]["quat"]) for p in params]
    left_hip_roll = [p["targets"][JOINT_NAMES.index("left_hip_roll")] for p in params]
    assert corr(roll, left_hip_roll) > 0.8
    assert max(roll) - min(roll) > 0.08
    # The gyro roll rate is the derivative of the trunk roll.
    rate = [(b - a) / DT for a, b in zip(roll, roll[1:], strict=False)]
    gyro_x = [p["imu"]["gyro"][0] for p in params[1:]]
    assert corr(rate, gyro_x) > 0.5


def test_standing_still_keeps_legs_quiet():
    params = run(held_sim("idle"), 200)
    for p in params:
        assert all(p["targets"][j] == 0.0 for j in (*LEFT_LEG, *RIGHT_LEG))
        assert abs(roll_from_quat(p["imu"]["quat"])) < 0.03
        assert all(abs(g) < 0.1 for g in p["imu"]["gyro"][:2])


def test_gait_is_reproducible_with_a_seed():
    def strip(lines):
        out = []
        for line in lines:
            try:
                p = json.loads(line)["params"]
            except ValueError:
                out.append(len(line))  # a truncated line from fault injection
                continue
            p.pop("t_ns")
            out.append(p)
        return out

    a, b = WonderDuckSim(seed=11), WonderDuckSim(seed=11)
    lines_a = [line for _ in range(1500) for line in a.lines(0.1)]
    lines_b = [line for _ in range(1500) for line in b.lines(0.1)]
    assert strip(lines_a) == strip(lines_b)
