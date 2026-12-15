"""
Duckomo streaming job: Kafka -> Bronze -> Silver -> Gold (Delta Lake).

Bronze  envelopes         every message exactly as received, plus Kafka metadata
Silver  robot_state       one row per frame, normalized to the canonical schema, quality flagged, deduplicated
Silver  servo_readings    one row per joint per frame
Gold    device_health_1m  one row per device per minute
Gold    alerts            one row per device, alert type and minute (first seen, last seen, peak)
Gold    walk_sessions     one row per walk (duration, displacement, falls, max servo temperature)

The robot's native format is handled only in normalize.py.
Runs locally with Docker Compose and on Databricks with config changes only.
"""

import os

from pyspark.sql import SparkSession
from pyspark.sql import functions as F

from normalize import dedupe_robot_state, parse_envelopes, to_robot_state, to_servo_readings

KAFKA_BOOTSTRAP = os.getenv("KAFKA_BOOTSTRAP", "kafka:9092")
KAFKA_TOPIC = os.getenv("KAFKA_TOPIC", "robot.telemetry.raw")
LAKE = os.getenv("LAKE_PATH", "/data/lake")
CHECKPOINTS = os.getenv("CHECKPOINT_PATH", "/data/checkpoints")

TILT_WARN_DEG = 45.0
OVERHEAT_C = 65.0
LOW_VOLTAGE_V = 7.0  # same default as the robot runtime's own low voltage threshold
# A walk ends after this long with no motion command and no fall. Short pauses between steps
# and a fall followed by recovery stay inside the same walk.
WALK_GAP = "5 seconds"


def to_walk_sessions(valid_robot_state, gap=WALK_GAP):
    """Valid Silver frames -> gold.walk_sessions, one row per walk per device.

    A frame is active when the robot is commanded to move or is fallen. Active frames closer
    together than `gap` form one session (a Spark session window on captured_at, so it works
    on a stream with the captured_at watermark and on a batch DataFrame alike).
    """
    active = valid_robot_state.where((F.col("cmd_vx_m_s") != 0) | (F.col("cmd_vyaw_rad_s") != 0) | F.col("fallen"))
    return (
        active.groupBy(F.session_window("captured_at", gap).alias("session"), "device_id")
        .agg(
            F.count("*").alias("frames"),
            F.min("robot_t_s").alias("_t0"),
            F.max("robot_t_s").alias("_t1"),
            F.min_by("odom_x_m", "robot_t_s").alias("_x0"),
            F.min_by("odom_y_m", "robot_t_s").alias("_y0"),
            F.max_by("odom_x_m", "robot_t_s").alias("_x1"),
            F.max_by("odom_y_m", "robot_t_s").alias("_y1"),
            F.sum(F.col("fallen").cast("int")).alias("fall_frames"),
            F.max("max_servo_temp_c").alias("max_servo_temp_c"),
            F.round(F.min("supply_voltage_v"), 2).alias("min_supply_voltage_v"),
            F.round(F.avg("cmd_vx_m_s"), 3).alias("avg_cmd_vx_m_s"),
        )
        .select(
            "device_id",
            F.col("session.start").alias("walk_start"),
            F.col("session.end").alias("walk_end"),
            # robot clock, so a late or replayed batch does not stretch the duration
            F.round(F.col("_t1") - F.col("_t0"), 2).alias("duration_s"),
            "frames",
            # straight line from first to last odometry position of the walk
            F.round(F.sqrt((F.col("_x1") - F.col("_x0")) ** 2 + (F.col("_y1") - F.col("_y0")) ** 2), 3).alias(
                "displacement_m"
            ),
            "fall_frames",
            (F.col("fall_frames") > 0).alias("had_fall"),
            "max_servo_temp_c",
            "min_supply_voltage_v",
            "avg_cmd_vx_m_s",
        )
    )


def to_device_health_1m(valid_robot_state):
    """Valid Silver frames -> gold.device_health_1m, one row per device per minute."""
    return (
        valid_robot_state.groupBy(F.window("captured_at", "1 minute"), "device_id")
        .agg(
            F.count("*").alias("frames"),
            F.sum(F.when(F.col("cmd_vx_m_s") > 0, 1).otherwise(0)).alias("walking_frames"),
            F.sum(F.col("fallen").cast("int")).alias("fallen_frames"),
            F.round(F.max(F.greatest(F.abs("roll_deg"), F.abs("pitch_deg"))), 1).alias("max_tilt_deg"),
            F.max("max_servo_temp_c").alias("max_servo_temp_c"),
            F.round(F.min("supply_voltage_v"), 2).alias("min_supply_voltage_v"),
            F.round(F.avg("total_current_ma"), 0).alias("avg_total_current_ma"),
            F.round(F.avg("loop_hz"), 2).alias("avg_loop_hz"),
            (F.max("loop_missed_total") - F.min("loop_missed_total")).alias("loop_missed"),
        )
        .select(
            F.col("window.start").alias("window_start"),
            F.col("window.end").alias("window_end"),
            "device_id",
            "frames",
            "walking_frames",
            "fallen_frames",
            "max_tilt_deg",
            "max_servo_temp_c",
            "min_supply_voltage_v",
            "avg_total_current_ma",
            "avg_loop_hz",
            "loop_missed",
        )
    )


def to_alerts(valid_robot_state):
    """Valid Silver frames -> gold.alerts, one row per device, alert type and minute."""
    tilt = F.greatest(F.abs("roll_deg"), F.abs("pitch_deg"))
    alert_types = F.array_compact(
        F.array(
            F.when(F.col("fallen"), F.lit("FALL_DETECTED")),
            F.when(~F.col("fallen") & (tilt > TILT_WARN_DEG), F.lit("TILT_WARNING")),
            F.when(F.col("max_servo_temp_c") > OVERHEAT_C, F.lit("SERVO_OVERHEAT")),
            F.when(F.col("supply_voltage_v") < LOW_VOLTAGE_V, F.lit("LOW_VOLTAGE")),
        )
    )
    return (
        valid_robot_state.withColumn("alert_type", F.explode(alert_types))
        .withColumn(
            "metric",
            F.when(F.col("alert_type") == "SERVO_OVERHEAT", F.col("max_servo_temp_c"))
            .when(F.col("alert_type") == "LOW_VOLTAGE", F.col("supply_voltage_v"))
            .otherwise(tilt),
        )
        .groupBy(F.window("captured_at", "1 minute"), "device_id", "alert_type")
        .agg(
            F.min("captured_at").alias("first_seen"),
            F.max("captured_at").alias("last_seen"),
            F.count("*").alias("frames"),
            F.round(F.max("metric"), 2).alias("peak_value"),
            F.round(F.min("metric"), 2).alias("min_value"),
        )
        .select(
            F.col("window.start").alias("window_start"),
            "device_id",
            "alert_type",
            "first_seen",
            "last_seen",
            "frames",
            "peak_value",
            "min_value",
        )
    )


def spark_session():
    return (
        SparkSession.builder.appName("robostream")
        .config("spark.sql.extensions", "io.delta.sql.DeltaSparkSessionExtension")
        .config("spark.sql.catalog.spark_catalog", "org.apache.spark.sql.delta.catalog.DeltaCatalog")
        .config("spark.sql.shuffle.partitions", "4")
        .getOrCreate()
    )


def write(df, name, path, mode="append"):
    return (
        df.writeStream.format("delta")
        .option("checkpointLocation", f"{CHECKPOINTS}/{name}")
        .outputMode(mode)
        .queryName(name)
        .start(f"{LAKE}/{path}")
    )


def main():
    spark = spark_session()
    spark.sparkContext.setLogLevel("WARN")

    # ---------- Bronze: land everything, never drop data ----------
    bronze = (
        spark.readStream.format("kafka")
        .option("kafka.bootstrap.servers", KAFKA_BOOTSTRAP)
        .option("subscribe", KAFKA_TOPIC)
        .option("startingOffsets", "earliest")
        .load()
        .select(
            F.col("key").cast("string").alias("device_key"),
            F.col("value").cast("string").alias("payload"),
            "topic",
            "partition",
            "offset",
            F.col("timestamp").alias("kafka_ts"),
            F.current_timestamp().alias("ingest_ts"),
        )
    )
    write(bronze, "bronze_envelopes", "bronze/envelopes")

    # ---------- Silver ----------
    envelopes = parse_envelopes(bronze).withWatermark("captured_at", "2 minutes")

    # A repeated frame has the same robot clock, so (device_id, robot_t_ns) is the natural key.
    # Unparseable rows have no robot clock and are all kept (see dedupe_robot_state).
    robot_state = dedupe_robot_state(to_robot_state(envelopes))
    write(robot_state, "silver_robot_state", "silver/robot_state")

    servo_readings = to_servo_readings(envelopes)
    write(servo_readings, "silver_servo_readings", "silver/servo_readings")

    valid = robot_state.where("is_valid")

    # ---------- Gold: 1 minute device health ----------
    write(to_device_health_1m(valid), "gold_device_health_1m", "gold/device_health_1m")

    # ---------- Gold: alerts, one row per device, type and minute ----------
    write(to_alerts(valid), "gold_alerts", "gold/alerts")

    # ---------- Gold: walk sessions, one row per walk ----------
    write(to_walk_sessions(valid), "gold_walk_sessions", "gold/walk_sessions")

    spark.streams.awaitAnyTermination()


if __name__ == "__main__":
    main()
