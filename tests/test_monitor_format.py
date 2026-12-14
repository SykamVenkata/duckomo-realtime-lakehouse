"""Every simulator line must keep the `robotctl monitor --json` wire format.

Runs the simulator as a real process, the same way it is piped into the edge publisher,
and checks the raw bytes on stdout: one compact JSON-RPC 2.0 robot.state notification per
line, newline terminated, nothing else on the stream.
"""

import json
import os
import subprocess
import sys

SIM = os.path.join(os.path.dirname(__file__), "..", "simulator", "duck_simulator.py")
PREFIX = '{"jsonrpc":"2.0","method":"robot.state","params":{'


def run_sim(count, fault_rate, seed=3):
    out = subprocess.run(
        [
            sys.executable,
            SIM,
            "--seed",
            str(seed),
            "--count",
            str(count),
            "--fault-rate",
            str(fault_rate),
            "--no-realtime",
        ],
        check=True,
        capture_output=True,
    )
    assert out.stderr == b""
    return out.stdout.decode("utf-8")


def test_every_line_is_a_compact_robot_state_notification():
    text = run_sim(1500, 0.0)
    assert text.endswith("\n") and "\r" not in text
    lines = text.split("\n")[:-1]
    assert len(lines) == 1500
    for line in lines:
        msg = json.loads(line)
        assert line == json.dumps(msg, separators=(",", ":")), "not compact single line JSON"
        assert line.startswith(PREFIX)
        assert msg["jsonrpc"] == "2.0" and msg["method"] == "robot.state" and "id" not in msg
        assert isinstance(msg["params"], dict)


def test_faults_never_break_line_framing():
    text = run_sim(6000, 0.02)
    assert text.endswith("\n") and "\r" not in text
    lines = text.split("\n")[:-1]
    assert len(lines) >= 6000  # repeated frames add lines, truncation never removes one
    truncated = 0
    for line in lines:
        assert line.startswith(PREFIX)  # even a truncated line is the start of a real frame
        try:
            json.loads(line)
        except ValueError:
            truncated += 1
    assert truncated > 0
