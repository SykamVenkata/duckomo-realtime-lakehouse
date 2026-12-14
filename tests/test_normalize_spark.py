"""Spark tests for streaming/normalize.py.

Skipped unless pyspark is installed (pip install -r qa/requirements-uat.txt, plus Java), so the
QA unit job skips them; the uat workflow runs the same code over a full simulator session.
"""

import json
import os
import sys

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
