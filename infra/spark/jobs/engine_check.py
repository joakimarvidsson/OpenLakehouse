"""Batch smoke job for the Spark job runner (``./olh spark-submit /opt/olh/jobs/engine_check.py [table]``).

Reads an Iceberg table through the read-only ``lakehouse`` catalog and prints one machine-readable line.
"""

import sys

from pyspark.sql import SparkSession

table = sys.argv[1] if len(sys.argv) > 1 else "lakehouse.gld_markets.fct_daily_features"
spark = SparkSession.builder.appName("olh-engine-check").getOrCreate()
row = spark.sql(f"SELECT count(*) AS n, count(DISTINCT symbol) AS symbols FROM {table}").collect()[0]  # noqa: S608
print(f"OLH_ENGINE_CHECK table={table} rows={row.n} symbols={row.symbols}", flush=True)
spark.stop()
sys.exit(0 if row.n > 0 else 1)
