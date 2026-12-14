"""Print row counts and a sample from each Delta table in the local lake."""

import os

from pyspark.sql import SparkSession

LAKE = os.getenv("LAKE_PATH", "/data/lake")
TABLES = [
    "bronze/envelopes",
    "silver/robot_state",
    "silver/servo_readings",
    "gold/device_health_1m",
    "gold/alerts",
    "gold/walk_sessions",
]

spark = (
    SparkSession.builder.appName("robostream-inspect")
    .config("spark.sql.extensions", "io.delta.sql.DeltaSparkSessionExtension")
    .config("spark.sql.catalog.spark_catalog", "org.apache.spark.sql.delta.catalog.DeltaCatalog")
    .getOrCreate()
)
spark.sparkContext.setLogLevel("ERROR")

for table in TABLES:
    path = f"{LAKE}/{table}"
    try:
        df = spark.read.format("delta").load(path)
    except Exception:
        print(f"\n== {table}: not created yet")
        continue
    print(f"\n== {table}: {df.count()} rows")
    df.orderBy(df.columns[0], ascending=False).show(5, truncate=60)
