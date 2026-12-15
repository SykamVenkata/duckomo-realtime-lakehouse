"""Spark tests for streaming/normalize.py.

Skipped unless pyspark is installed (pip install -r qa/requirements-uat.txt, plus Java), so the
QA unit job skips them and the QA Spark job runs them; the uat workflow runs the same code over a full
simulator session.
"""

import json
import os
import sys
from datetime import datetime, timedelta

import pytest

pyspark = pytest.importorskip("pyspark")

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, os.path.join(ROOT, "streaming"))
sys.path.insert(0, os.path.join(ROOT, "simulator"))
sys.path.insert(0, os.path.join(ROOT, "edge"))

from pyspark.sql import SparkSession  # noqa: E402
from pyspark.sql import functions as F  # noqa: E402

from duck_simulator import WonderDuckSim  # noqa: E402
from edge_publisher import make_envelope  # noqa: E402
from normalize import dedupe_robot_state, parse_envelopes, to_robot_state  # noqa: E402


@pytest.fixture(scope="module")
def spark():
    os.environ.setdefault("PYSPARK_PYTHON", sys.executable)  # workers use the same Python as the tests
    s = (
        SparkSession.builder.master("local[1]")
        .config("spark.ui.enabled", "false")
        .config("spark.sql.shuffle.partitions", "1")
        .config("spark.sql.session.timeZone", "UTC")
        .getOrCreate()
    )
    yield s
    s.stop()


def bronze(spark, lines):
    envs = [json.dumps(make_envelope(line, "duck-01", i + 1)) for i, line in enumerate(lines)]
    df = spark.createDataFrame([(e,) for e in envs], ["payload"])
    return df.select(
        "payload",
        F.to_timestamp(F.get_json_object("payload", "$.captured_at")).alias("kafka_ts"),
        F.current_timestamp().alias("ingest_ts"),
    )


def test_dedupe_drops_repeats_but_keeps_every_unparseable_row(spark):
    sim = WonderDuckSim(seed=3, fault_rate=0.0)
    frame = json.dumps(sim.frame(0.1))
    other = json.dumps(sim.frame(0.1))
    lines = [frame, frame, other, '{"jsonrpc":"2.0","met', "not json", '{"truncated":']
    state = to_robot_state(parse_envelopes(bronze(spark, lines)))
    out = dedupe_robot_state(state)
    assert out.count() == 5  # one repeat dropped, all three unparseable rows kept
    assert out.where(F.col("robot_t_ns").isNull()).count() == 3
    assert out.where("is_valid").count() == 2


def test_same_unparseable_envelope_delivered_twice_is_dropped_once(spark):
    env = json.dumps(make_envelope("not json", "duck-01", 9))
    df = spark.createDataFrame([(env,), (env,)], ["payload"]).select(
        "payload",
        F.to_timestamp(F.get_json_object("payload", "$.captured_at")).alias("kafka_ts"),
        F.current_timestamp().alias("ingest_ts"),
    )
    assert dedupe_robot_state(to_robot_state(parse_envelopes(df))).count() == 1


def test_dedupe_keeps_gold_watermark_moving_on_a_stream(spark, tmp_path):
    """Regression: a split and union dedupe stalled every watermark based Gold output."""
    sim = WonderDuckSim(seed=4, fault_rate=0.0)
    first, later = tmp_path / "first", tmp_path / "in"
    first.mkdir()
    later.mkdir()

    def write(path, start_s, count, unparseable_at=None):
        base = datetime(2026, 12, 21, 18, 0, 0)
        lines = []
        for i in range(count):
            t = base + timedelta(seconds=start_s + i)
            raw = "garbage" if i == unparseable_at else json.dumps(sim.frame(1.0))
            env = make_envelope(raw, "duck-01", start_s + i + 1, captured_at=t.isoformat(timespec="milliseconds") + "Z")
            lines.append(json.dumps(env))
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    write(later / "a.jsonl", 0, 60, unparseable_at=0)  # only one unparseable line, right at the start
    raw = spark.readStream.text(str(later))
    bronze = raw.select(
        F.col("value").alias("payload"),
        F.to_timestamp(F.get_json_object("value", "$.captured_at")).alias("kafka_ts"),
        F.current_timestamp().alias("ingest_ts"),
    )
    env = parse_envelopes(bronze).withWatermark("captured_at", "10 seconds")
    valid = dedupe_robot_state(to_robot_state(env)).where("is_valid")
    per_minute = valid.groupBy(F.window("captured_at", "10 seconds")).count()
    q = (
        per_minute.writeStream.format("memory")
        .queryName("per_minute")
        .outputMode("append")
        .option("checkpointLocation", str(tmp_path / "ck"))
        .start()
    )
    try:
        q.processAllAvailable()
        write(first / "b.jsonl", 300, 5)  # five minutes later
        (first / "b.jsonl").rename(later / "b.jsonl")
        q.processAllAvailable()
        rows = spark.table("per_minute").count()
    finally:
        q.stop()
    assert rows >= 5  # windows of the first minute were closed and emitted


def test_walk_sessions_split_on_pauses_and_count_falls(spark):
    from telemetry_stream import to_walk_sessions

    t0 = datetime(2026, 12, 21, 18, 0, 0)
    rows = []

    def add(start_s, end_s, vx, fallen=False, x0=0.0):
        for i in range(int((end_s - start_s) * 10)):
            t = start_s + i / 10
            rows.append(
                ("duck-01", t0 + timedelta(seconds=t), t, vx, 0.0, fallen, x0 + vx * (t - start_s), 0.0, 40.0, 8.1)
            )

    add(0, 10, 0.12)  # walk 1
    add(10, 12, 0.0)  # 2 s pause, still walk 1
    add(12, 20, 0.12, x0=1.2)
    add(20, 22, 0.0, fallen=True, x0=2.16)  # fall inside walk 1
    add(22, 35, 0.0)  # 13 s idle ends walk 1
    add(35, 45, 0.12)  # walk 2
    cols = ["device_id", "captured_at", "robot_t_s", "cmd_vx_m_s", "cmd_vyaw_rad_s", "fallen"]
    cols += ["odom_x_m", "odom_y_m", "max_servo_temp_c", "supply_voltage_v"]
    walks = to_walk_sessions(spark.createDataFrame(rows, cols)).orderBy("walk_start").collect()

    assert len(walks) == 2
    first, second = walks
    assert first["had_fall"] and first["fall_frames"] == 20
    assert first["duration_s"] == 21.9 and first["frames"] == 200
    assert second["had_fall"] is False and second["duration_s"] == 9.9
    assert abs(second["displacement_m"] - 0.12 * 9.9) < 1e-3


def test_servo_health_daily_aggregates_and_flags_drift(spark):
    from servo_health_daily import to_servo_health_daily

    base = datetime(2026, 12, 20, 12, 0, 0)
    rows = []
    for day in range(9):  # 8 normal days, then a hot day
        temp = 70.0 if day == 8 else 40.0
        for i in range(10):
            t = base + timedelta(days=day, seconds=i)
            t_ns = (day * 100 + i) * 1_000_000
            for joint_index, joint, current in ((3, "left_knee", 500.0), (13, "right_knee", 300.0)):
                hot = temp if joint == "left_knee" else 40.0
                rows.append(("duck-01", t, t_ns, joint_index, joint, 0.01, current, 20.0, hot, i % 2 == 0))
    rows.append(rows[0])  # a repeated frame must not count twice
    cols = ["device_id", "captured_at", "robot_t_ns", "joint_index", "joint", "tracking_error_rad"]
    cols += ["current_ma", "load_percent", "temp_c", "moving"]
    out = to_servo_health_daily(spark.createDataFrame(rows, cols))

    first = out.where("joint = 'left_knee' and day = '2026-12-20'").first()
    assert first["readings"] == 10 and first["baseline_avg_temp_c"] is None and first["moving_share"] == 0.5
    hot = out.where("joint = 'left_knee' and day = '2026-12-28'").first()
    assert hot["avg_temp_c"] == 70.0 and hot["baseline_avg_temp_c"] == 40.0 and hot["temp_drift_c"] == 30.0
    calm = out.where("joint = 'right_knee' and day = '2026-12-28'").first()
    assert calm["temp_drift_c"] == 0.0 and calm["current_drift_ma"] == 0.0
