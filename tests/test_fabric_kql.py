"""The Fabric KQL pack must use the same alert thresholds and quality codes as the Spark pipeline."""

import os
import re

ROOT = os.path.join(os.path.dirname(__file__), "..")
KQL = os.path.join(ROOT, "fabric", "kql")


def read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as f:
        return f.read()


def python_constant(source, name):
    return float(re.search(rf"^{name} = ([0-9.]+)", source, flags=re.M).group(1))


def kql_let(source, name):
    return float(re.search(rf"^let {name} = ([0-9.]+);", source, flags=re.M).group(1))


def test_alert_thresholds_match_the_streaming_job():
    stream = read("streaming", "telemetry_stream.py")
    alerts = read("fabric", "kql", "20_alerts.kql")
    assert kql_let(alerts, "tilt_warn_deg") == python_constant(stream, "TILT_WARN_DEG")
    assert kql_let(alerts, "overheat_c") == python_constant(stream, "OVERHEAT_C")
    assert kql_let(alerts, "low_voltage_v") == python_constant(stream, "LOW_VOLTAGE_V")


def test_quality_codes_match_the_data_contract():
    function = read("fabric", "kql", "00_robot_state_function.kql")
    codes = set(re.findall(r'^\s*iff\(.*, "(\w+)", ""\)', function, flags=re.M))
    rules = read("docs", "DATA_CONTRACT.md").split("## Quality rules", 1)[1].split("##", 1)[0]
    documented = set(re.findall(r"^\| `(\w+)` \|", rules, flags=re.M))
    assert codes == documented - {"late_arrival"}  # late_arrival needs Kafka time, not in the Eventhouse


def test_walk_gap_matches_the_streaming_job():
    stream = read("streaming", "telemetry_stream.py")
    gap_s = int(re.search(r'^WALK_GAP = "(\d+) seconds"', stream, flags=re.M).group(1))
    assert re.search(rf"^let gap = {gap_s}s;", read("fabric", "kql", "30_walk_sessions.kql"), flags=re.M)


def test_every_kql_file_is_listed_in_the_doc():
    doc = read("docs", "FABRIC.md")
    for name in sorted(os.listdir(KQL)):
        assert f"`{name}`" in doc, name
