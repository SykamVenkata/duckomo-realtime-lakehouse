"""Spark tests for streaming/fabric_batch.py and the generated Fabric notebook.

Skipped unless pyspark is installed, like tests/test_normalize_spark.py; the QA Spark job runs them.
"""

import json
import os
import sys
from datetime import date

import pytest

pyspark = pytest.importorskip("pyspark")

ROOT = os.path.join(os.path.dirname(__file__), "..")
for folder in ("streaming", "simulator", "edge"):
    sys.path.insert(0, os.path.join(ROOT, folder))

from pyspark.sql import SparkSession  # noqa: E402
from pyspark.sql import functions as F  # noqa: E402

from duck_simulator import WonderDuckSim  # noqa: E402
from edge_publisher import make_envelope  # noqa: E402
from fabric_batch import build_gold, build_silver, eventstream_to_bronze  # noqa: E402

DAY = "2026-12-21"


@pytest.fixture(scope="module")
def spark():
    os.environ.setdefault("PYSPARK_PYTHON", sys.executable)
    s = (
        SparkSession.builder.master("local[1]")
        .config("spark.ui.enabled", "false")
        .config("spark.sql.shuffle.partitions", "1")
        .config("spark.sql.session.timeZone", "UTC")
        .getOrCreate()
    )
    yield s
    s.stop()


def envelopes(count=120, garbage_at=5):
    """Seeded simulator frames at 10 Hz, one second of captured time apart per 10 frames."""
    sim = WonderDuckSim(seed=11, fault_rate=0.0)
    out = []
    for i in range(count):
        raw = "not json" if i == garbage_at else json.dumps(sim.frame(0.1))
        captured = f"{DAY}T18:{i // 600:02d}:{(i // 10) % 60:02d}.{(i % 10) * 100:03d}Z"
        out.append(make_envelope(raw, "duck-01", i + 1, captured_at=captured))
    return out


def eventstream_table(spark, payload_as_string=False):
    """Rows shaped like an Eventstream lakehouse destination: envelope fields as columns plus event hub times."""
    rows = []
    for env in envelopes():
        row = dict(env)
        if payload_as_string and row.get("payload") is not None:
            row["payload"] = json.dumps(row["payload"])
        row["EventEnqueuedUtcTime"] = env["captured_at"]
        row["EventProcessedUtcTime"] = env["captured_at"]
        rows.append(json.dumps(row))
    df = spark.read.json(spark.sparkContext.parallelize(rows))
    if payload_as_string:
        assert dict(df.dtypes)["payload"] == "string"
    return df


def silver_counts(spark, payload_as_string):
    robot_state, servo = build_silver(eventstream_to_bronze(eventstream_table(spark, payload_as_string)))
    return robot_state.count(), robot_state.where("is_valid").count(), servo.count()


def test_struct_and_string_payloads_give_the_same_silver(spark):
    as_struct = silver_counts(spark, payload_as_string=False)
    assert as_struct == silver_counts(spark, payload_as_string=True)
    frames, valid, joints = as_struct
    assert frames == 120  # the unparseable line stays in Silver, flagged
    assert valid == 119
    assert joints == 119 * 15


def test_silver_and_gold_carry_a_day_partition(spark):
    robot_state, servo = build_silver(eventstream_to_bronze(eventstream_table(spark)))
    assert {r.day for r in robot_state.select("day").distinct().collect()} == {date(2026, 12, 21)}
    gold = build_gold(robot_state, servo, date(2026, 12, 21))
    assert set(gold) == {"device_health_1m", "alerts", "walk_sessions", "servo_health_daily"}
    for name, df in gold.items():
        assert "day" in df.columns, name
    assert gold["device_health_1m"].agg(F.sum("frames")).first()[0] == 119
    assert gold["servo_health_daily"].count() == 15  # one row per joint for the day


def test_gold_keeps_only_days_from_first_day(spark):
    robot_state, servo = build_silver(eventstream_to_bronze(eventstream_table(spark)))
    gold = build_gold(robot_state, servo, date(2026, 12, 22))
    assert all(df.count() == 0 for df in gold.values())


def test_generated_notebook_library_runs_on_its_own(spark):
    """The notebook's code cells must define everything the run cell needs, with no repo imports."""
    with open(os.path.join(ROOT, "fabric", "notebooks", "nb_duckomo_medallion.ipynb"), encoding="utf-8") as f:
        cells = json.load(f)["cells"]
    namespace = {"spark": spark}
    library = [c for c in cells if c["cell_type"] == "code"][1:-1]  # skip parameters and the run cell
    for cell in library:
        exec("".join(cell["source"]), namespace)  # noqa: S102
    robot_state, servo = namespace["build_silver"](namespace["eventstream_to_bronze"](eventstream_table(spark)))
    assert robot_state.count() == 120
    assert callable(namespace["run"]) and callable(namespace["find_bronze_table"])
