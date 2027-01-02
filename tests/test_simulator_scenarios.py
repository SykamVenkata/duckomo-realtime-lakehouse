"""Scenario modes: each one must hold the duck in its situation, keep the contract and repeat with --seed."""

import json
import math
import os
import re
import subprocess
import sys

import pytest

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", "simulator"))
sys.path.insert(0, os.path.join(HERE, "..", "qa"))

from duck_simulator import SCENARIOS, WonderDuckSim  # noqa: E402
from frame_contract import check_frame  # noqa: E402

SIM = os.path.join(HERE, "..", "simulator", "duck_simulator.py")
DT = 0.1  # 10 Hz, the simulator default


def run(scenario, n=600, seed=11, fault_rate=0.0):
    sim = WonderDuckSim(seed=seed, fault_rate=fault_rate, scenario=scenario)
    lines = []
    for _ in range(n):
        lines.extend(sim.lines(DT))
    return lines


def params(scenario, n=600, seed=11):
    return [json.loads(line)["params"] for line in run(scenario, n, seed)]


def supply_v(p):
    return min(s["voltage"] for s in p["servo_status"])


def max_temp(p):
    return max(s["temperature"] for s in p["servo_status"])


def pitch_deg(p):
    w, x, y, z = p["imu"]["quat"]
    return math.degrees(math.asin(max(-1.0, min(1.0, 2 * (w * y - z * x)))))


def without_clock(line):
    # t_ns starts from the host's monotonic clock, like the robot's own; everything else must repeat.
    return re.sub(r'"t_ns":\d+', "", line)


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_every_scenario_keeps_the_contract(scenario):
    for line in run(scenario, n=300):
        quality, violations = check_frame(json.loads(line))
        assert violations == [], (scenario, violations)
        assert quality == [], (scenario, quality)


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_same_seed_gives_same_frames(scenario):
    a = [without_clock(line) for line in run(scenario, n=300, seed=5, fault_rate=0.02)]
    b = [without_clock(line) for line in run(scenario, n=300, seed=5, fault_rate=0.02)]
    assert a == b


def test_unknown_scenario_is_rejected():
    with pytest.raises(ValueError):
        WonderDuckSim(scenario="moonwalk")


def test_idle_stands_still():
    ps = params("idle")
    assert all(p["move"]["applied"] == [0.0, 0.0, 0.0] for p in ps)
    assert ps[-1]["odom"]["position"] == [0.0, 0.0, 0.0]
    assert not any(p["safety"]["fallen"] for p in ps)


def test_walk_goes_straight_ahead_without_falling():
    ps = params("walk")
    assert all(p["move"]["applied"][0] > 0 and p["move"]["applied"][2] == 0 for p in ps)
    assert ps[-1]["odom"]["position"][0] > 5.0 and ps[-1]["odom"]["yaw"] == 0.0
    assert not any(p["safety"]["fallen"] for p in ps)


def test_turn_rotates():
    ps = params("turn")
    assert all(p["move"]["applied"][2] > 0 for p in ps)
    assert len({p["odom"]["yaw"] for p in ps}) > 100


def test_slope_pitches_the_trunk_and_loads_the_legs():
    slope, walk = params("slope"), params("walk")
    assert min(pitch_deg(p) for p in slope) > 5.0
    assert max(abs(pitch_deg(p)) for p in walk) < 5.0

    def mean_load(ps):
        return sum(abs(s["load_percent"]) for p in ps for s in p["servo_status"]) / len(ps)

    assert mean_load(slope) > 1.2 * mean_load(walk)


def test_fall_cycle_falls_and_recovers_every_ten_seconds():
    ps = params("fall", n=300)  # 30 seconds, three cycles
    fallen = [p["safety"]["fallen"] for p in ps]
    starts = [i for i in range(1, len(fallen)) if fallen[i] and not fallen[i - 1]]
    assert len(starts) == 3
    assert starts[1] - starts[0] == starts[2] - starts[1] == 100
    assert not fallen[-1]  # recovered at the end of the last cycle
    assert sum(fallen) == 60  # two seconds down per cycle


def test_low_battery_crosses_the_warning_within_a_minute():
    ps = params("low_battery")
    assert supply_v(ps[0]) > 7.0
    first_low = next(i for i, p in enumerate(ps) if supply_v(p) < 7.0)
    assert first_low * DT < 60
    assert all(supply_v(p) < 7.0 for p in ps[first_low + 20 :])  # stays low, no battery swap


def test_overheat_knee_heats_the_left_knee_first():
    ps = params("overheat_knee")
    knee = 3  # left_knee
    hot = next(i for i, p in enumerate(ps) if max_temp(p) > 65)
    assert hot * DT < 60
    temps = ps[hot]["servo_status"]
    assert temps[knee]["temperature"] == max_temp(ps[hot])


def test_cli_scenario_flag():
    out = subprocess.run(
        [
            sys.executable,
            SIM,
            "--scenario",
            "fall",
            "--seed",
            "1",
            "--count",
            "80",
            "--fault-rate",
            "0",
            "--no-realtime",
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.splitlines()
    assert len(out) == 80
    assert any(json.loads(line)["params"]["safety"]["fallen"] for line in out)
