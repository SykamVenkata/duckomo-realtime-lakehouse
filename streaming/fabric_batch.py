"""
Fabric batch jobs: Eventstream Bronze table -> Silver -> Gold, in Fabric lakehouses.

The streaming job (telemetry_stream.py) builds Silver and Gold from Kafka in one long running
Spark query. In Fabric, Eventstream already lands every envelope in a Bronze lakehouse table,
so the same transforms run here as a scheduled batch instead: each run recomputes the last few
days and overwrites only those day partitions. That makes every run safe to repeat, and a late
replay from the edge spool is picked up by the next run.

The transforms are the ones in normalize.py, telemetry_stream.py and servo_health_daily.py.
This module only adapts the Eventstream table shape and handles reading and writing.
fabric/notebooks/nb_duckomo_medallion.ipynb is generated from these files by
scripts/build_fabric_notebook.py, so the notebook never drifts from the tested code.
"""

from datetime import date, timedelta

from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F
from pyspark.sql import types as T

from normalize import dedupe_robot_state, envelope_schema, parse_envelopes, to_robot_state, to_servo_readings
from servo_health_daily import BASELINE_DAYS, to_servo_health_daily
from telemetry_stream import to_alerts, to_device_health_1m, to_walk_sessions

# Columns Eventstream adds to every event it writes to a lakehouse table.
EVENTSTREAM_ENQUEUED = "EventEnqueuedUtcTime"
EVENTSTREAM_PROCESSED = "EventProcessedUtcTime"
ENVELOPE_FIELDS = [f.name for f in envelope_schema.fields]


def find_bronze_table(spark: SparkSession, database: str) -> str:
    """Name of the first table in `database` that has the envelope columns device_id and captured_at."""
    for table in spark.catalog.listTables(database):
        columns = {c.name for c in spark.catalog.listColumns(table.name, database)}
        if {"device_id", "captured_at"} <= columns:
            return table.name
    raise ValueError(f"no table with device_id and captured_at in {database}; set BRONZE_TABLE")


def eventstream_to_bronze(events: DataFrame) -> DataFrame:
    """Eventstream lakehouse rows -> the Bronze shape parse_envelopes expects.

    Eventstream writes each top level envelope field as its own column. Depending on the
    destination settings, the nested `payload` lands as a struct or as a JSON string, so a
    string payload is parsed first. The envelope is then serialised back to one JSON string,
    which keeps normalize.py the only place that knows the wire format.
    """
    payload_field = envelope_schema["payload"].dataType
    columns = []
    for name in ENVELOPE_FIELDS:
        if name not in events.columns:
            continue
        col = F.col(name)
        if name == "payload" and isinstance(events.schema[name].dataType, T.StringType):
            col = F.from_json(col, payload_field)
        columns.append(col.alias(name))
    enqueued = F.col(EVENTSTREAM_ENQUEUED) if EVENTSTREAM_ENQUEUED in events.columns else None
    processed = F.col(EVENTSTREAM_PROCESSED) if EVENTSTREAM_PROCESSED in events.columns else None
    captured = F.to_timestamp("captured_at")
    return events.select(
        F.to_json(F.struct(*columns)).alias("payload"),
        # kafka_ts drives the late_arrival rule: the time the event hub accepted the event
        (F.to_timestamp(enqueued) if enqueued is not None else captured).alias("kafka_ts"),
        (F.to_timestamp(processed) if processed is not None else F.current_timestamp()).alias("ingest_ts"),
    )


def build_silver(bronze: DataFrame) -> tuple[DataFrame, DataFrame]:
    """Bronze -> (silver.robot_state, silver.servo_readings), each with a `day` partition column."""
    envelopes = parse_envelopes(bronze)
    robot_state = dedupe_robot_state(to_robot_state(envelopes))
    servo_readings = to_servo_readings(envelopes)
    return (
        robot_state.withColumn("day", F.to_date("captured_at")),
        servo_readings.withColumn("day", F.to_date("captured_at")),
    )


def build_gold(robot_state: DataFrame, servo_readings: DataFrame, first_day: date) -> dict[str, DataFrame]:
    """Silver -> every Gold table, each with a `day` partition column and only days from `first_day`."""
    valid = robot_state.where("is_valid")
    since = F.lit(first_day)
    return {
        "device_health_1m": to_device_health_1m(valid)
        .withColumn("day", F.to_date("window_start"))
        .where(F.col("day") >= since),
        "alerts": to_alerts(valid).withColumn("day", F.to_date("window_start")).where(F.col("day") >= since),
        # a walk that runs past midnight belongs to the day it started
        "walk_sessions": to_walk_sessions(valid)
        .withColumn("day", F.to_date("walk_start"))
        .where(F.col("day") >= since),
        "servo_health_daily": to_servo_health_daily(servo_readings).where(F.col("day") >= since),
    }


def write_days(df: DataFrame, table: str, first_day: date) -> int:
    """Overwrite only the day partitions from `first_day` on, so reruns and backfills are safe."""
    (
        df.write.format("delta")
        .mode("overwrite")
        .partitionBy("day")
        .option("replaceWhere", f"day >= '{first_day.isoformat()}'")
        .saveAsTable(table)
    )
    return df.count()


def run(
    spark: SparkSession,
    bronze_table: str,
    silver_db: str,
    gold_db: str,
    lookback_days: int = 3,
    today: date | None = None,
) -> dict[str, int]:
    """One scheduled run: the last `lookback_days` of Bronze to Silver, then to Gold. Returns rows written."""
    today = today or date.today()
    first_day = today - timedelta(days=lookback_days - 1)
    # Gold servo drift compares against the week before, so Silver reads that week back too.
    baseline_day = first_day - timedelta(days=BASELINE_DAYS)
    written = {}

    events = spark.read.table(bronze_table).where(F.to_date(F.to_timestamp("captured_at")) >= F.lit(first_day))
    robot_state, servo_readings = build_silver(eventstream_to_bronze(events))
    written[f"{silver_db}.robot_state"] = write_days(robot_state, f"{silver_db}.robot_state", first_day)
    written[f"{silver_db}.servo_readings"] = write_days(servo_readings, f"{silver_db}.servo_readings", first_day)

    silver_state = spark.read.table(f"{silver_db}.robot_state").where(F.col("day") >= F.lit(first_day))
    silver_servo = spark.read.table(f"{silver_db}.servo_readings").where(F.col("day") >= F.lit(baseline_day))
    for name, df in build_gold(silver_state, silver_servo, first_day).items():
        written[f"{gold_db}.{name}"] = write_days(df, f"{gold_db}.{name}", first_day)
    return written
