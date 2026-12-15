"""UAT report gates: the report must fail loudly and still be written."""

import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "qa"))

from uat_report import gates, main  # noqa: E402

RUN = {"frames": 1000, "seed": 1, "fault_rate": 0.01, "hz": 10.0, "ref": "test"}


def contract(**over):
    base = {
        "mode": "envelope",
        "lines": 1010,
        "clean_frames": 980,
        "frames_with_quality_issues": 30,
        "frames_with_violations": 0,
        "duplicate_frames": 10,
        "seq_gaps": 0,
        "quality_issues": {"imu_missing": 10, "servo_temp_out_of_range": 10, "unparseable": 10},
        "contract_violations": {},
        "violation_examples": [],
    }
    base.update(over)
    return base


def silver(**over):
    base = {
        "bronze_rows": 1010,
        "silver_rows_before_dedupe": 1010,
        "silver_rows": 1000,
        "duplicates_removed": 10,
        "valid_rows": 980,
        "invalid_rows": 30,
        "dq_issues": {"imu_missing": 20, "unparseable": 10},
        "servo_reading_rows": 15000,
        "fall_frames": 3,
        "overheat_frames": 5,
        "low_voltage_frames": 0,
        "walk_sessions": 4,
        "walks_with_falls": 1,
        "avg_walk_duration_s": 30.0,
        "max_walk_duration_s": 60.0,
        "total_walk_displacement_m": 9.5,
    }
    base.update(over)
    return base


def failed(results):
    return [name for name, ok, _ in results if not ok]


def test_healthy_run_passes_every_gate():
    assert failed(gates(RUN, contract(), silver(), require_silver=True)) == []


def test_contract_violation_fails():
    assert failed(gates(RUN, contract(frames_with_violations=2), None)) == ["No contract violations"]


def test_lost_frames_fail():
    assert "Every simulated frame reached Bronze" in failed(gates(RUN, contract(lines=900), None))


def test_no_faults_detected_fails_when_faults_were_injected():
    no_faults = contract(quality_issues={}, frames_with_quality_issues=0)
    assert failed(gates(RUN, no_faults, None)) == ["Injected faults were detected"]
    assert failed(gates({**RUN, "fault_rate": 0.0}, no_faults, None)) == []


def test_missing_spark_summary_fails_only_when_required():
    assert failed(gates(RUN, contract(), None, require_silver=True)) == ["Spark Silver check ran"]
    assert failed(gates(RUN, contract(), None)) == []


def test_normalizer_disagreement_fails():
    assert failed(gates(RUN, contract(), silver(invalid_rows=29))) == [
        "Normalizer and validator agree on invalid frames"
    ]


def test_collapsed_unparseable_rows_fail():
    # all 10 unparseable rows share a null key; collapsing them removes 9 extra rows
    collapsed = silver(silver_rows=991, duplicates_removed=19)
    assert failed(gates(RUN, contract(), collapsed)) == ["Dedupe removed only repeated frames"]


def test_no_walk_sessions_fails():
    assert failed(gates(RUN, contract(), silver(walk_sessions=0, walks_with_falls=0))) == ["Gold walk sessions built"]


def test_cli_writes_report_even_when_failing(tmp_path):
    c = tmp_path / "contract.json"
    c.write_text(json.dumps(contract(frames_with_violations=1)), encoding="utf-8")
    out = tmp_path / "report"
    rc = main(["--contract", str(c), "--frames", "1000", "--seed", "1", "--fault-rate", "0.01", "--out-dir", str(out)])
    assert rc == 1
    report = json.loads((out / "report.json").read_text(encoding="utf-8"))
    assert report["result"] == "fail"
    md = (out / "report.md").read_text(encoding="utf-8")
    assert "Result: **FAIL**" in md and "Silver check skipped" in md


def test_cli_passes_with_silver(tmp_path):
    c, s = tmp_path / "contract.json", tmp_path / "silver.json"
    c.write_text(json.dumps(contract()), encoding="utf-8")
    s.write_text(json.dumps(silver()), encoding="utf-8")
    out = tmp_path / "report"
    args = ["--contract", str(c), "--silver", str(s), "--require-silver", "--frames", "1000", "--seed", "1"]
    assert main([*args, "--fault-rate", "0.01", "--out-dir", str(out)]) == 0
    assert "Result: **PASS**" in (out / "report.md").read_text(encoding="utf-8")
