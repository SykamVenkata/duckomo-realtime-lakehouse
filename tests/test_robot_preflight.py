"""Robot preflight: a first capture of robotctl monitor --json must get a clear READY or NOT READY."""

import json
import os
import sys

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, os.path.join(ROOT, "simulator"))
sys.path.insert(0, os.path.join(ROOT, "qa"))

from robot_preflight import inspect, main  # noqa: E402

from duck_simulator import WonderDuckSim  # noqa: E402


def capture(n=600, fault_rate=0.0, mutate=None):
    sim = WonderDuckSim(seed=8, fault_rate=fault_rate)
    lines = []
    for _ in range(n):
        for line in sim.lines(0.02):  # a 50 Hz runtime
            if mutate:
                msg = json.loads(line)
                mutate(msg["params"])
                line = json.dumps(msg)
            lines.append(line)
    return lines


def run(tmp_path, lines, capsys):
    path = tmp_path / "first_contact.jsonl"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    rc = main([str(path), "--report", str(tmp_path / "report.md")])
    return rc, capsys.readouterr().out


def test_simulator_capture_is_ready(tmp_path, capsys):
    rc, out = run(tmp_path, capture(), capsys)
    assert rc == 0 and "Result: **READY**" in out
    assert "| Frame rate | 50.0 Hz |" in out
    assert (tmp_path / "report.md").exists()


def test_firmware_extras_and_missing_blocks_are_reported_but_not_blocking(tmp_path, capsys):
    def firmware(p):
        p["tof_mm"] = 412
        p["move"]["limited_by"] = []
        p["safety"]["estop"] = False
        del p["servo_status"]
        del p["currents_ma"]

    rc, out = run(tmp_path, capture(mutate=firmware), capsys)
    assert rc == 0
    assert "safety.estop" in out and "tof_mm" in out and "move.limited_by" not in out
    assert "optional blocks never sent: currents_ma, servo_status" in out


def test_shape_change_blocks(tmp_path, capsys):
    def firmware(p):
        p["head"] = p["head"][:3]

    rc, out = run(tmp_path, capture(n=50, mutate=firmware), capsys)
    assert rc == 1 and "NOT READY" in out and "shape:head" in out


def test_clock_going_backwards_blocks():
    lines = capture(n=10)
    lines[5], lines[6] = lines[6], lines[5]
    assert inspect(lines)["clock_backwards"] == 1


def test_empty_capture_blocks(tmp_path, capsys):
    rc, out = run(tmp_path, ["robotctl: command not found"], capsys)
    assert rc == 1 and "no parseable robot.state frames" in out
