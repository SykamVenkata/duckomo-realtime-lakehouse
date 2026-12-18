"""Live status for duckomo.com: numbers come from the run, bad frames never reach telemetry."""

import json
import os
import subprocess
import sys

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from live_status import HISTORY_KEEP, main, telemetry  # noqa: E402


def bronze_run(tmp_path, count=600, fault_rate=0.02, seed=7):
    sim = subprocess.run(
        [
            sys.executable,
            os.path.join(ROOT, "simulator", "duck_simulator.py"),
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
        text=True,
    )
    edge = subprocess.run(
        [
            sys.executable,
            os.path.join(ROOT, "edge", "edge_publisher.py"),
            "--sink",
            "stdout",
            "--source",
            "duck_simulator",
            "--event-time",
            "robot",
        ],
        input=sim.stdout,
        check=True,
        capture_output=True,
        text=True,
    )
    path = tmp_path / "bronze.jsonl"
    path.write_text(edge.stdout, encoding="utf-8")
    return path


def test_telemetry_uses_only_clean_frames(tmp_path):
    t = telemetry(str(bronze_run(tmp_path)))
    assert 0 < t["frames"] <= 600
    assert t["max_servo_c"] < 120  # injected out of range temperatures are skipped
    assert 5 < t["min_supply_v"] < 9
    assert 0 <= t["max_tilt_deg"] <= 180
    assert t["distance_m"] >= 0


def test_missing_bronze_gives_empty_telemetry():
    assert telemetry("does-not-exist.jsonl")["frames"] == 0


def test_status_and_history_files(tmp_path):
    report = {
        "result": "pass",
        "run": {"frames": 600, "seed": 7, "fault_rate": 0.02, "hz": 10.0},
        "gates": [{"name": "a", "passed": True}, {"name": "b", "passed": True}],
        "bronze": {
            "lines": 610,
            "clean_frames": 590,
            "frames_with_quality_issues": 20,
            "duplicate_frames": 10,
            "frames_with_violations": 0,
            "seq_gaps": 0,
            "quality_issues": {"imu_missing": 12, "unparseable": 8},
        },
        "silver": None,
    }
    rp = tmp_path / "report.json"
    rp.write_text(json.dumps(report), encoding="utf-8")
    prev = tmp_path / "prev.json"
    prev.write_text(json.dumps([{"t": f"old{i}", "ok": True} for i in range(HISTORY_KEEP)]), encoding="utf-8")
    out = tmp_path / "live"
    rc = main(
        [
            "--report",
            str(rp),
            "--bronze",
            str(bronze_run(tmp_path)),
            "--elapsed",
            "6",
            "--tests",
            "99",
            "--history-in",
            str(prev),
            "--no-api",
            "--out-dir",
            str(out),
        ]
    )
    assert rc == 0
    status = json.loads((out / "status.json").read_text(encoding="utf-8"))
    assert status["source"] == "simulated"
    assert status["run"]["ok"] is True
    assert status["run"]["gates_passed"] == 2
    assert status["run"]["frames_per_s"] == 100
    assert status["quality"]["pass_rate"] == round(100 * 590 / 610, 2)
    assert status["engineering"]["tests"] == 99
    history = json.loads((out / "history.json").read_text(encoding="utf-8"))
    assert len(history) == HISTORY_KEEP
    assert history[-1]["t"] == status["updated"]


def test_failed_or_missing_report_is_not_healthy(tmp_path):
    out = tmp_path / "live"
    main(["--report", str(tmp_path / "none.json"), "--bronze", "none", "--no-api", "--out-dir", str(out)])
    status = json.loads((out / "status.json").read_text(encoding="utf-8"))
    assert status["run"]["ok"] is False
