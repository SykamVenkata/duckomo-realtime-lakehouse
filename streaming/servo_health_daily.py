"""
Duckomo batch job: silver.servo_readings -> gold.servo_health_daily (one row per device, joint and day).

Servo wear shows up slowly (a knee that runs a little hotter or draws a little more current
each week), so this is a daily batch over Silver rather than another streaming query. It
recomputes the last few days and overwrites only those day partitions, so it can run as often
as you like and is safe to rerun after a late replay from the edge spool.

    docker compose run --rm servo-health            # local stack, last 3 days
    DAYS=30 docker compose run --rm servo-health    # backfill a month
"""

import os
from datetime import datetime, timedelta, timezone

from pyspark.sql import DataFrame, SparkSession, Window
from pyspark.sql import functions as F

LAKE = os.getenv("LAKE_PATH", "/data/lake")
DAYS = int(os.getenv("DAYS", "3"))
BASELINE_DAYS = 7  # drift is today's average against the average of the 7 days before
# The Spark image ships an older Python than the repo's 3.12, so no datetime.UTC here.
UTC = timezone.utc  # noqa: UP017


def to_servo_health_daily(servo_readings: DataFrame) -> DataFrame:
    """Silver servo readings -> daily health per device and joint, with drift against the previous week."""
    daily = (
        # repeated frames repeat every joint row; keep one per frame and joint
        servo_readings.dropDuplicates(["device_id", "robot_t_ns", "joint_index"])
        .withColumn("day", F.to_date("captured_at"))
        .groupBy("device_id", "joint_index", "joint", "day")
        .agg(
            F.count("*").alias("readings"),
            F.round(F.avg("temp_c"), 2).alias("avg_temp_c"),
            F.max("temp_c").alias("max_temp_c"),
            F.round(F.avg("current_ma"), 1).alias("avg_current_ma"),
            F.max("current_ma").alias("max_current_ma"),
            F.round(F.avg(F.abs("tracking_error_rad")), 4).alias("avg_abs_tracking_error_rad"),
            F.round(F.max(F.abs("tracking_error_rad")), 4).alias("max_abs_tracking_error_rad"),
            F.round(F.avg(F.abs("load_percent")), 1).alias("avg_abs_load_percent"),
            F.round(F.avg(F.col("moving").cast("double")), 3).alias("moving_share"),
        )
    )
    # Days are numbered so the baseline covers calendar days, even when some days have no data.
    day_n = F.datediff("day", F.lit("1970-01-01"))
    week_before = Window.partitionBy("device_id", "joint_index").orderBy(day_n).rangeBetween(-BASELINE_DAYS, -1)
    return (
        daily.withColumn("baseline_avg_temp_c", F.round(F.avg("avg_temp_c").over(week_before), 2))
        .withColumn("baseline_avg_current_ma", F.round(F.avg("avg_current_ma").over(week_before), 1))
        .withColumn("temp_drift_c", F.round(F.col("avg_temp_c") - F.col("baseline_avg_temp_c"), 2))
        .withColumn("current_drift_ma", F.round(F.col("avg_current_ma") - F.col("baseline_avg_current_ma"), 1))
    )


def main():
    spark = (
        SparkSession.builder.appName("duckomo-servo-health-daily")
        .config("spark.sql.extensions", "io.delta.sql.DeltaSparkSessionExtension")
        .config("spark.sql.catalog.spark_catalog", "org.apache.spark.sql.delta.catalog.DeltaCatalog")
        .config("spark.sql.session.timeZone", "UTC")
        .getOrCreate()
    )
    spark.sparkContext.setLogLevel("WARN")
    first_day = (datetime.now(UTC) - timedelta(days=DAYS - 1)).date()
    # read the baseline week too, but only write the recomputed days
    readings = (
        spark.read.format("delta")
        .load(f"{LAKE}/silver/servo_readings")
        .where(F.to_date("captured_at") >= F.lit(first_day - timedelta(days=BASELINE_DAYS)))
    )
    health = to_servo_health_daily(readings).where(F.col("day") >= F.lit(first_day))
    (
        health.write.format("delta")
        .mode("overwrite")
        .partitionBy("day")
        .option("replaceWhere", f"day >= '{first_day.isoformat()}'")
        .save(f"{LAKE}/gold/servo_health_daily")
    )
    print(f"gold/servo_health_daily: wrote {health.count()} rows for days from {first_day}")


if __name__ == "__main__":
    main()
