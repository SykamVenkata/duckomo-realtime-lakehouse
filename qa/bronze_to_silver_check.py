"""
UAT step: run the real normalizer over Bronze envelopes in a local batch Spark session.

The streaming job lands Kafka messages in Bronze and normalizes them to Silver. UAT has no
Kafka or Delta, so this script rebuilds the same Bronze columns from an envelope JSON lines
file (what `edge_publisher.py --sink stdout` writes) and calls the unchanged functions in
streaming/normalize.py. That exercises the exact Silver code path, quality flags and the
natural key deduplication, then writes a JSON summary for the UAT report.

Needs pyspark and Java (the UAT workflow installs both):
    python qa/bronze_to_silver_check.py bronze.jsonl --out silver-summary.json
"""

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "streaming"))

from pyspark.sql import SparkSession  # noqa: E402
from pyspark.sql import functions as F  # noqa: E402

from normalize import dedupe_robot_state, parse_envelopes, to_robot_state, to_servo_readings  # noqa: E402
from telemetry_stream import to_walk_sessions  # noqa: E402

# Same thresholds as the Gold alert rules in streaming/telemetry_stream.py
OVERHEAT_C = 65.0
LOW_VOLTAGE_V = 7.0


def bronze_from_jsonl(spark, path):
    """Rebuild the Bronze columns the streaming job writes, without Kafka."""
    raw = spark.read.text(path).where(F.length(F.trim("value")) > 0)
    captured = F.to_timestamp(F.get_json_object("value", "$.captured_at"))
    return raw.select(
        F.get_json_object("value", "$.device_id").alias("device_key"),
        F.col("value").alias("payload"),
        # No broker here, so Kafka time equals capture time and nothing is late.
        captured.alias("kafka_ts"),
        F.current_timestamp().alias("ingest_ts"),
    )


def summarize(spark, path):
    bronze = bronze_from_jsonl(spark, path).cache()
    envelopes = parse_envelopes(bronze)
    state = to_robot_state(envelopes).cache()
    deduped = dedupe_robot_state(state)  # the same function the streaming job uses
    servo = to_servo_readings(envelopes)

    issues = state.select(F.explode("dq_issues").alias("issue")).groupBy("issue").count().orderBy("issue").collect()
    totals = state.agg(
        F.count("*").alias("rows"),
        F.sum(F.when(F.col("is_valid"), 1).otherwise(0)).alias("valid"),
        F.sum(F.when(F.col("fallen") & F.col("is_valid"), 1).otherwise(0)).alias("fall_frames"),
        F.sum(F.when((F.col("max_servo_temp_c") > OVERHEAT_C) & F.col("is_valid"), 1).otherwise(0)).alias(
            "overheat_frames"
        ),
        F.sum(F.when((F.col("supply_voltage_v") < LOW_VOLTAGE_V) & F.col("is_valid"), 1).otherwise(0)).alias(
            "low_voltage_frames"
        ),
    ).first()
    rows = totals["rows"]
    silver_rows = deduped.count()
    walks = (
        to_walk_sessions(deduped.where("is_valid"))
        .agg(
            F.count("*").alias("walks"),
            F.sum(F.col("had_fall").cast("int")).alias("walks_with_falls"),
            F.round(F.avg("duration_s"), 1).alias("avg_duration_s"),
            F.round(F.max("duration_s"), 1).alias("max_duration_s"),
            F.round(F.sum("displacement_m"), 1).alias("total_displacement_m"),
        )
        .first()
    )
    return {
        "bronze_rows": bronze.count(),
        "silver_rows_before_dedupe": rows,
        "silver_rows": silver_rows,
        "duplicates_removed": rows - silver_rows,
        "valid_rows": totals["valid"],
        "invalid_rows": rows - totals["valid"],
        "dq_issues": {r["issue"]: r["count"] for r in issues},
        "servo_reading_rows": servo.count(),
        "fall_frames": totals["fall_frames"],
        "overheat_frames": totals["overheat_frames"],
        "low_voltage_frames": totals["low_voltage_frames"],
        "walk_sessions": walks["walks"],
        "walks_with_falls": walks["walks_with_falls"] or 0,
        "avg_walk_duration_s": walks["avg_duration_s"],
        "max_walk_duration_s": walks["max_duration_s"],
        "total_walk_displacement_m": walks["total_displacement_m"],
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run streaming/normalize.py over Bronze envelopes in batch mode")
    ap.add_argument("path", help="envelope JSON lines file")
    ap.add_argument("--out", default=None, help="write the summary JSON here")
    args = ap.parse_args(argv)

    spark = (
        SparkSession.builder.appName("duckomo-uat")
        .master("local[2]")
        .config("spark.sql.shuffle.partitions", "4")
        .config("spark.sql.session.timeZone", "UTC")
        .config("spark.ui.enabled", "false")
        .getOrCreate()
    )
    spark.sparkContext.setLogLevel("ERROR")
    try:
        summary = summarize(spark, args.path)
    finally:
        spark.stop()
    text = json.dumps(summary, indent=2)
    print(text)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(text + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
