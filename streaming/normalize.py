"""
Normalizer: WonderDuck native robot.state frames -> Duckomo canonical schema.

This is the only module that knows the robot's wire format. If a firmware update
renames or moves a field, this file changes and nothing downstream does.

Native source: Hiwonder/wonderduck, duck-ipc-proto RobotState (sent by
`robotctl monitor --json` as a JSON-RPC 2.0 "robot.state" notification).
"""

from pyspark.sql import Column, DataFrame
from pyspark.sql import functions as F
from pyspark.sql import types as T

JOINT_NAMES = [
    "left_hip_yaw",
    "left_hip_roll",
    "left_hip_pitch",
    "left_knee",
    "left_ankle",
    "neck_pitch",
    "head_pitch",
    "head_yaw",
    "head_roll",
    "mouth",
    "right_hip_yaw",
    "right_hip_roll",
    "right_hip_pitch",
    "right_knee",
    "right_ankle",
]
NUM_JOINTS = len(JOINT_NAMES)

# Servo temperatures at or above this are treated as bad readings, not real heat.
# (The servos are configured with a 120 °C protection limit.)
MAX_VALID_TEMP_C = 150.0
LATE_ARRIVAL_SECONDS = 5

# ---------------------------------------------------------------- native schemas
servo_status_schema = T.StructType(
    [
        T.StructField("raw", T.IntegerType()),
        T.StructField("load_percent", T.DoubleType()),
        T.StructField("voltage", T.DoubleType()),
        T.StructField("temperature", T.DoubleType()),
        T.StructField("packet_status", T.IntegerType()),
        T.StructField("register_status", T.IntegerType()),
        T.StructField("moving", T.BooleanType()),
    ]
)

robot_state_schema = T.StructType(
    [
        T.StructField("t", T.DoubleType()),
        T.StructField("t_ns", T.LongType()),
        T.StructField(
            "move",
            T.StructType(
                [
                    T.StructField("requested", T.ArrayType(T.DoubleType())),
                    T.StructField("applied", T.ArrayType(T.DoubleType())),
                    T.StructField("limited_by", T.ArrayType(T.StringType())),
                ]
            ),
        ),
        T.StructField("head", T.ArrayType(T.DoubleType())),
        T.StructField("policy", T.StringType()),
        T.StructField(
            "safety",
            T.StructType(
                [
                    T.StructField("fallen", T.BooleanType()),
                    T.StructField("limp", T.BooleanType()),
                    T.StructField("gravity", T.ArrayType(T.DoubleType())),
                    T.StructField("gain", T.IntegerType()),
                ]
            ),
        ),
        T.StructField(
            "loop",
            T.StructType(
                [
                    T.StructField("hz", T.DoubleType()),
                    T.StructField("missed", T.LongType()),
                ]
            ),
        ),
        T.StructField("joints", T.ArrayType(T.DoubleType())),
        T.StructField("targets", T.ArrayType(T.DoubleType())),
        T.StructField("velocities", T.ArrayType(T.DoubleType())),
        T.StructField("currents_ma", T.ArrayType(T.DoubleType())),
        T.StructField("servo_status", T.ArrayType(servo_status_schema)),
        T.StructField(
            "odom",
            T.StructType(
                [
                    T.StructField("position", T.ArrayType(T.DoubleType())),
                    T.StructField("yaw", T.DoubleType()),
                ]
            ),
        ),
        T.StructField(
            "imu",
            T.StructType(
                [
                    T.StructField("gyro", T.ArrayType(T.DoubleType())),
                    T.StructField("quat", T.ArrayType(T.DoubleType())),
                ]
            ),
        ),
    ]
)

envelope_schema = T.StructType(
    [
        T.StructField("envelope_version", T.StringType()),
        T.StructField("device_id", T.StringType()),
        T.StructField("seq", T.LongType()),
        T.StructField("captured_at", T.StringType()),
        T.StructField("source", T.StringType()),
        T.StructField(
            "payload",
            T.StructType(
                [
                    T.StructField("jsonrpc", T.StringType()),
                    T.StructField("method", T.StringType()),
                    T.StructField("params", robot_state_schema),
                ]
            ),
        ),
        T.StructField("payload_raw", T.StringType()),
    ]
)


# ---------------------------------------------------------------- helpers
def _deg(c: Column) -> Column:
    return F.round(F.degrees(c), 2)


def quat_roll(q: Column) -> Column:
    """Roll from a scalar first quaternion [w, x, y, z]."""
    w, x, y, z = (q[i] for i in range(4))
    return F.atan2(2 * (w * x + y * z), 1 - 2 * (x * x + y * y))


def quat_pitch(q: Column) -> Column:
    w, x, y, z = (q[i] for i in range(4))
    s = 2 * (w * y - z * x)
    return F.asin(F.greatest(F.lit(-1.0), F.least(F.lit(1.0), s)))


def quat_yaw(q: Column) -> Column:
    w, x, y, z = (q[i] for i in range(4))
    return F.atan2(2 * (w * z + x * y), 1 - 2 * (y * y + z * z))


# ---------------------------------------------------------------- normalizer
def parse_envelopes(bronze: DataFrame) -> DataFrame:
    """Bronze rows (payload string + Kafka metadata) -> parsed envelope columns."""
    return (
        bronze.withColumn("e", F.from_json("payload", envelope_schema))
        .select(
            "e.*",
            F.col("kafka_ts"),
            F.col("ingest_ts"),
        )
        .withColumn("captured_at", F.to_timestamp("captured_at"))
    )


def to_robot_state(env: DataFrame) -> DataFrame:
    """Parsed envelopes -> silver.robot_state (one row per frame, canonical names)."""
    p = F.col("payload.params")
    valid_temps = F.filter(p["servo_status"]["temperature"], lambda t: t < MAX_VALID_TEMP_C)
    df = env.select(
        "device_id",
        "seq",
        "captured_at",
        "source",
        "envelope_version",
        F.col("payload.method").alias("method"),
        p["t"].alias("robot_t_s"),
        p["t_ns"].alias("robot_t_ns"),
        p["policy"].alias("policy"),
        p["safety"]["fallen"].alias("fallen"),
        p["safety"]["limp"].alias("limp"),
        _deg(quat_roll(p["imu"]["quat"])).alias("roll_deg"),
        _deg(quat_pitch(p["imu"]["quat"])).alias("pitch_deg"),
        _deg(quat_yaw(p["imu"]["quat"])).alias("yaw_deg"),
        p["imu"]["gyro"][2].alias("yaw_rate_rad_s"),
        p["move"]["applied"][0].alias("cmd_vx_m_s"),
        p["move"]["applied"][2].alias("cmd_vyaw_rad_s"),
        p["odom"]["position"][0].alias("odom_x_m"),
        p["odom"]["position"][1].alias("odom_y_m"),
        p["odom"]["yaw"].alias("odom_yaw_rad"),
        p["loop"]["hz"].alias("loop_hz"),
        p["loop"]["missed"].alias("loop_missed_total"),
        F.array_min(p["servo_status"]["voltage"]).alias("supply_voltage_v"),
        F.array_max(valid_temps).alias("max_servo_temp_c"),
        F.round(F.aggregate(p["currents_ma"], F.lit(0.0), lambda acc, c: acc + c), 1).alias("total_current_ma"),
        F.size(p["joints"]).alias("joint_count"),
        F.array_max(p["servo_status"]["temperature"]).alias("_raw_max_temp"),
        F.col("payload_raw").isNotNull().alias("_unparsed_line"),
        "kafka_ts",
        "ingest_ts",
    )
    dq = F.array_compact(
        F.array(
            F.when(F.col("_unparsed_line") | F.col("robot_t_ns").isNull(), F.lit("unparseable")),
            F.when(F.col("method") != "robot.state", F.lit("unexpected_method")),
            F.when(F.col("roll_deg").isNull(), F.lit("imu_missing")),
            F.when(F.col("_raw_max_temp") >= MAX_VALID_TEMP_C, F.lit("servo_temp_out_of_range")),
            F.when(F.col("joint_count") != NUM_JOINTS, F.lit("joint_count_mismatch")),
            F.when(
                F.col("kafka_ts").cast("double") - F.col("captured_at").cast("double") > LATE_ARRIVAL_SECONDS,
                F.lit("late_arrival"),
            ),
        )
    )
    return (
        df.withColumn("dq_issues", dq)
        # late arrival is informational: the event is still correct, just late
        .withColumn("is_valid", F.size(F.array_remove("dq_issues", "late_arrival")) == 0)
        .drop("_raw_max_temp", "_unparsed_line")
    )


def dedupe_robot_state(robot_state: DataFrame) -> DataFrame:
    """Drop repeated frames on the natural key (device_id, robot_t_ns), keeping every unparseable row.

    A repeated frame carries the same robot clock, so the natural key finds it. Rows with no
    robot clock (unparseable lines) would all share a null key, and Spark treats null keys as
    equal, so they get a key of their own from the envelope instead (edge seq and capture
    time). Each unparseable line therefore stays in Silver, while the same envelope delivered
    twice (for example replayed from the edge spool) is still dropped once.

    This is one dedupe over one stream on purpose: splitting the stream and unioning it back
    gives each branch its own event time watermark, and the rarely used branch then holds the
    global watermark back, which stalls every Gold aggregation downstream.

    On a stream this uses the watermark set on captured_at; on a batch DataFrame (UAT, tests)
    it is a plain dropDuplicates.
    """
    dedupe_key = F.coalesce(
        F.col("robot_t_ns").cast("string"),
        F.concat_ws(":", F.lit("unparsed"), F.col("seq").cast("string"), F.col("captured_at").cast("string")),
    )
    keyed = robot_state.withColumn("_dedupe_key", dedupe_key)
    key = ["device_id", "_dedupe_key"]
    keyed = keyed.dropDuplicatesWithinWatermark(key) if robot_state.isStreaming else keyed.dropDuplicates(key)
    return keyed.drop("_dedupe_key")


def to_servo_readings(env: DataFrame) -> DataFrame:
    """Parsed envelopes -> silver.servo_readings (one row per joint per frame)."""
    p = F.col("payload.params")
    names = F.array(*[F.lit(n) for n in JOINT_NAMES])

    def at(arr, i):
        return F.element_at(arr, i + 1)  # element_at is 1 based and returns null when missing

    per_joint = F.transform(
        F.sequence(F.lit(0), F.size(p["joints"]) - 1),
        lambda i: F.struct(
            i.alias("joint_index"),
            at(names, i).alias("joint"),
            at(p["joints"], i).alias("position_rad"),
            at(p["targets"], i).alias("target_rad"),
            at(p["velocities"], i).alias("velocity_rad_s"),
            at(p["currents_ma"], i).alias("current_ma"),
            at(p["servo_status"], i).alias("status"),
        ),
    )
    return (
        env.where(F.size(p["joints"]) > 0)
        .select("device_id", "captured_at", p["t_ns"].alias("robot_t_ns"), F.explode(per_joint).alias("j"))
        .select(
            "device_id",
            "captured_at",
            "robot_t_ns",
            F.col("j.joint_index").alias("joint_index"),
            F.col("j.joint").alias("joint"),
            F.round("j.position_rad", 4).alias("position_rad"),
            F.round("j.target_rad", 4).alias("target_rad"),
            F.round(F.col("j.position_rad") - F.col("j.target_rad"), 4).alias("tracking_error_rad"),
            F.col("j.velocity_rad_s").alias("velocity_rad_s"),
            F.col("j.current_ma").alias("current_ma"),
            F.col("j.status.load_percent").alias("load_percent"),
            F.col("j.status.temperature").alias("temp_c"),
            F.col("j.status.voltage").alias("voltage_v"),
            F.col("j.status.moving").alias("moving"),
        )
        .where(F.col("temp_c").isNull() | (F.col("temp_c") < MAX_VALID_TEMP_C))
    )
