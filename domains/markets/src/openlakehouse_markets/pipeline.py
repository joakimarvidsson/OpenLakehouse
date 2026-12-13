"""Markets medallion pipeline: synthetic OHLCV → Bronze → Silver → Gold features.

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_markets.ohlcv_raw``        raw rows exactly as delivered + ingestion metadata (append-only)
* ``slv_markets.ohlcv_daily``      typed, validated, de-duplicated daily bars (upsert on symbol+date)
* ``slv_markets.ohlcv_rejects``    quarantined rows with the rejection reason (dead-letter table)
* ``gld_markets.dim_symbol``       symbol reference dimension
* ``gld_markets.fct_daily_features`` reusable per-symbol daily features (returns, volatility, momentum…)

Incrementality: Silver keeps a watermark (``olh.watermark.bronze_ingested_at``) in its table
properties and only processes Bronze rows ingested after it. Re-running the same date range is
idempotent for Silver/Gold (upsert by key; Gold is rebuilt from Silver).
"""

from __future__ import annotations

import datetime as dt

import pyarrow as pa
import pyarrow.compute as pc
from openlakehouse.lakehouse.tables import conform, ensure_namespace, ensure_table, set_properties
from openlakehouse.pipelines.base import DataQualityError, Param, Pipeline, Step, StepContext, StepOutcome
from openlakehouse.quality import validate
from pyiceberg.partitioning import PartitionField, PartitionSpec
from pyiceberg.schema import Schema
from pyiceberg.transforms import MonthTransform
from pyiceberg.types import (
    DateType,
    DoubleType,
    LongType,
    NestedField,
    StringType,
    TimestamptzType,
)

from . import synthetic
from .rules import GOLD_FEATURES_CONTRACT, SILVER_CONTRACT

BRONZE = "brz_markets.ohlcv_raw"
SILVER = "slv_markets.ohlcv_daily"
REJECTS = "slv_markets.ohlcv_rejects"
DIM_SYMBOL = "gld_markets.dim_symbol"
FEATURES = "gld_markets.fct_daily_features"
SOURCE = "synthetic://markets/ohlcv"
WATERMARK = "olh.watermark.bronze_ingested_at"

BRONZE_SCHEMA = Schema(
    NestedField(1, "symbol", StringType(), required=False, doc="Ticker as delivered by the source"),
    NestedField(2, "date", StringType(), required=False, doc="Trading date as delivered (ISO string)"),
    NestedField(3, "open", DoubleType(), required=False),
    NestedField(4, "high", DoubleType(), required=False),
    NestedField(5, "low", DoubleType(), required=False),
    NestedField(6, "close", DoubleType(), required=False),
    NestedField(7, "volume", LongType(), required=False),
    NestedField(8, "currency", StringType(), required=False),
    NestedField(9, "_source", StringType(), required=False, doc="Source URI"),
    NestedField(10, "_batch_id", StringType(), required=False, doc="Pipeline run that ingested the row"),
    NestedField(11, "_ingested_at", TimestamptzType(), required=False, doc="Ingestion timestamp (UTC)"),
)

SILVER_SCHEMA = Schema(
    NestedField(1, "symbol", StringType(), required=True, doc="Ticker symbol"),
    NestedField(2, "trade_date", DateType(), required=True, doc="Trading session date"),
    NestedField(3, "open", DoubleType(), required=True, doc="Opening price"),
    NestedField(4, "high", DoubleType(), required=True, doc="Session high"),
    NestedField(5, "low", DoubleType(), required=True, doc="Session low"),
    NestedField(6, "close", DoubleType(), required=True, doc="Closing price"),
    NestedField(7, "volume", LongType(), required=True, doc="Shares traded"),
    NestedField(8, "currency", StringType(), required=True, doc="ISO currency code"),
    NestedField(9, "_batch_id", StringType(), required=False, doc="Pipeline run that last wrote the row"),
    NestedField(10, "_ingested_at", TimestamptzType(), required=False, doc="Bronze ingestion time"),
    identifier_field_ids=[1, 2],
)
SILVER_SPEC = PartitionSpec(PartitionField(source_id=2, field_id=1000, transform=MonthTransform(), name="trade_month"))

REJECTS_SCHEMA = Schema(
    *[NestedField(f.field_id, f.name, f.field_type, required=False, doc=f.doc) for f in BRONZE_SCHEMA.fields],
    NestedField(12, "_reject_reason", StringType(), required=False, doc="Why the row was quarantined"),
)

DIM_SCHEMA = Schema(
    NestedField(1, "symbol", StringType(), required=True),
    NestedField(2, "name", StringType(), required=False),
    NestedField(3, "sector", StringType(), required=False),
    NestedField(4, "exchange", StringType(), required=False),
    NestedField(5, "currency", StringType(), required=False),
    NestedField(6, "first_date", DateType(), required=False),
    NestedField(7, "last_date", DateType(), required=False),
    NestedField(8, "trading_days", LongType(), required=False),
)

FEATURES_SCHEMA = Schema(
    NestedField(1, "symbol", StringType(), required=True),
    NestedField(2, "trade_date", DateType(), required=True),
    NestedField(3, "close", DoubleType(), required=False),
    NestedField(4, "ret_1d", DoubleType(), required=False, doc="Simple 1-day return"),
    NestedField(5, "ret_5d", DoubleType(), required=False, doc="Simple 5-day return"),
    NestedField(6, "ret_20d", DoubleType(), required=False, doc="Simple 20-day return"),
    NestedField(7, "vol_20d", DoubleType(), required=False, doc="20-day stdev of daily log returns"),
    NestedField(8, "sma_ratio_5_20", DoubleType(), required=False, doc="SMA(5)/SMA(20) - 1"),
    NestedField(9, "dollar_volume", DoubleType(), required=False, doc="close * volume"),
    NestedField(10, "range_pct", DoubleType(), required=False, doc="(high-low)/close"),
    NestedField(
        11,
        "ret_1d_xs_rank",
        DoubleType(),
        required=False,
        doc="Cross-sectional percentile rank of ret_1d on the date (0..1)",
    ),
    NestedField(
        12,
        "target_ret_fwd_5d",
        DoubleType(),
        required=False,
        doc="Forward 5-day return (label; NULL for the last 5 sessions). Never use as a feature.",
    ),
    identifier_field_ids=[1, 2],
)
FEATURES_SPEC = PartitionSpec(
    PartitionField(source_id=2, field_id=1000, transform=MonthTransform(), name="trade_month")
)


def _t(ident: str) -> str:
    return f"lakehouse.{ident}"


# ---------------------------------------------------------------------------------------------
def ingest_bronze(ctx: StepContext) -> StepOutcome:
    p = ctx.params
    start, end = dt.date.fromisoformat(p["start_date"]), dt.date.fromisoformat(p["end_date"])
    raw = synthetic.generate(p["symbols"], start, end, seed=p["seed"], corrupt=p["inject_errors"])
    ctx.log(f"Generated {raw.num_rows} synthetic rows for {p['symbols']} symbols {start}..{end}")
    if not ctx.quality(BRONZE, "batch is non-empty", raw.num_rows > 0, raw.num_rows, "> 0"):
        raise DataQualityError("empty source batch")

    ensure_namespace(ctx.catalog, "brz_markets", {"comment": "Bronze: raw market data"})
    tbl = ensure_table(ctx.catalog, BRONZE, BRONZE_SCHEMA, properties={"comment": "Raw OHLCV as delivered"})
    # Schema-drift detection: columns delivered that the Bronze table does not know about.
    drift = sorted(set(raw.column_names) - {f.name for f in tbl.schema().fields})
    ctx.quality(
        BRONZE, "no unexpected source columns (schema drift)", not drift, drift or "none", "none", warn_only=True
    )
    now = dt.datetime.now(dt.UTC)
    data = (
        raw.append_column("_source", pa.array([SOURCE] * raw.num_rows))
        .append_column("_batch_id", pa.array([ctx.run_id] * raw.num_rows))
        .append_column("_ingested_at", pa.array([now] * raw.num_rows, pa.timestamp("us", tz="UTC")))
    )
    tbl.append(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    tbl = ctx.catalog.load_table(BRONZE)
    ctx.lineage([SOURCE], [BRONZE])
    return StepOutcome(rows_in=raw.num_rows, rows_out=raw.num_rows, snapshot_id=tbl.current_snapshot().snapshot_id)


def refine_silver(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "slv_markets", {"comment": "Silver: cleaned, conformed market data"})
    silver = ensure_table(
        ctx.catalog,
        SILVER,
        SILVER_SCHEMA,
        SILVER_SPEC,
        properties={"comment": "Validated daily OHLCV bars", "write.upsert.enabled": "true"},
    )
    rejects = ensure_table(ctx.catalog, REJECTS, REJECTS_SCHEMA, properties={"comment": "Quarantined rows"})
    wm = silver.properties.get(WATERMARK)
    where = f"WHERE _ingested_at > TIMESTAMPTZ '{wm}'" if wm else ""
    batch = ctx.sql(f"SELECT * FROM {_t(BRONZE)} {where}")
    ctx.log(f"Incremental read from Bronze: {batch.num_rows} new rows (watermark={wm})")
    if batch.num_rows == 0:
        return StepOutcome(rows_in=0, rows_out=0, message="no new bronze rows")

    # Validation rules → reasons (first failing rule wins). Executed in DuckDB over the Arrow batch.
    import duckdb  # local: engine-level dependency of the platform

    con = duckdb.connect()
    con.register("batch", batch)
    classified = con.execute("""
        SELECT *, CASE
            WHEN symbol IS NULL OR trim(symbol) = '' THEN 'missing symbol'
            WHEN try_cast(date AS DATE) IS NULL THEN 'unparseable date'
            WHEN open IS NULL OR high IS NULL OR low IS NULL OR close IS NULL THEN 'null price'
            WHEN volume IS NULL OR volume < 0 THEN 'negative or null volume'
            WHEN open <= 0 OR high <= 0 OR low <= 0 OR close <= 0 THEN 'non-positive price'
            WHEN high < low THEN 'high below low'
            WHEN high < greatest(open, close) OR low > least(open, close) THEN 'open/close outside range'
            ELSE NULL END AS _reject_reason
        FROM batch""").to_arrow_table()
    bad = classified.filter(pc.is_valid(classified["_reject_reason"]))
    good = con.execute("""
        SELECT upper(trim(symbol)) AS symbol, CAST(date AS DATE) AS trade_date, open, high, low, close,
               volume, upper(currency) AS currency, _batch_id, _ingested_at
        FROM (SELECT *, row_number() OVER (PARTITION BY upper(trim(symbol)), CAST(date AS DATE)
                                           ORDER BY _ingested_at DESC) AS rn
              FROM classified WHERE _reject_reason IS NULL)
        WHERE rn = 1""").to_arrow_table()
    dup_count = classified.num_rows - bad.num_rows - good.num_rows
    reject_rate = bad.num_rows / classified.num_rows
    ctx.quality(SILVER, "reject rate below 5%", reject_rate < 0.05, f"{reject_rate:.3%}", "< 5%")
    ctx.quality(SILVER, "duplicate deliveries removed", True, dup_count, ">= 0")
    keys = con.execute("SELECT count(*) - count(DISTINCT (symbol, trade_date)) FROM good").fetchone()[0]
    if not ctx.quality(SILVER, "unique (symbol, trade_date)", keys == 0, keys, 0):
        raise DataQualityError("duplicate keys after de-duplication")
    validate(ctx, SILVER, SILVER_CONTRACT, good)

    if bad.num_rows:
        rejects.append(conform(bad, rejects), snapshot_properties={"olh.run_id": ctx.run_id})
        ctx.log(f"Quarantined {bad.num_rows} rows into {REJECTS}", "WARN")
    res = silver.upsert(conform(good, silver), join_cols=["symbol", "trade_date"])
    ctx.log(f"Silver upsert: {res.rows_inserted} inserted, {res.rows_updated} updated")
    new_wm = pc.max(batch["_ingested_at"]).as_py()
    silver = ctx.catalog.load_table(SILVER)
    set_properties(silver, **{WATERMARK: new_wm.isoformat()})
    silver = ctx.catalog.load_table(SILVER)
    ctx.lineage([BRONZE], [SILVER, REJECTS])
    return StepOutcome(
        rows_in=batch.num_rows,
        rows_out=good.num_rows,
        snapshot_id=silver.current_snapshot().snapshot_id,
        message=f"{bad.num_rows} rejected, {dup_count} duplicates dropped, "
        f"{res.rows_inserted} inserted, {res.rows_updated} updated",
    )


FEATURES_SQL = """
WITH base AS (
    SELECT symbol, trade_date, close, high, low, volume,
           ln(close / lag(close) OVER w) AS logret,
           close / lag(close) OVER w - 1 AS ret_1d,
           close / lag(close, 5) OVER w - 1 AS ret_5d,
           close / lag(close, 20) OVER w - 1 AS ret_20d,
           lead(close, 5) OVER w / close - 1 AS target_ret_fwd_5d,
           avg(close) OVER (w ROWS BETWEEN 4 PRECEDING AND CURRENT ROW) AS sma5,
           avg(close) OVER (w ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS sma20,
           count(*) OVER (w ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS n20
    FROM {silver}
    WINDOW w AS (PARTITION BY symbol ORDER BY trade_date)
)
SELECT symbol, trade_date, close, ret_1d, ret_5d, ret_20d,
       CASE WHEN n20 >= 20 THEN stddev_samp(logret) OVER
            (PARTITION BY symbol ORDER BY trade_date ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) END AS vol_20d,
       CASE WHEN n20 >= 20 THEN sma5 / sma20 - 1 END AS sma_ratio_5_20,
       close * volume AS dollar_volume,
       (high - low) / close AS range_pct,
       CASE WHEN ret_1d IS NOT NULL THEN percent_rank() OVER
            (PARTITION BY trade_date, ret_1d IS NULL ORDER BY ret_1d) END AS ret_1d_xs_rank,
       target_ret_fwd_5d
FROM base
ORDER BY symbol, trade_date
"""


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_markets", {"comment": "Gold: curated, reusable market features"})
    dim = ensure_table(ctx.catalog, DIM_SYMBOL, DIM_SCHEMA, properties={"comment": "Symbol reference dimension"})
    feats = ensure_table(
        ctx.catalog,
        FEATURES,
        FEATURES_SCHEMA,
        FEATURES_SPEC,
        properties={"comment": "Daily per-symbol features for research and ML"},
    )
    stats = ctx.sql(f"""SELECT symbol, min(trade_date) AS first_date, max(trade_date) AS last_date,
                               count(*) AS trading_days FROM {_t(SILVER)} GROUP BY symbol""")
    meta = pa.Table.from_pylist(synthetic.symbols(ctx.params["symbols"]))
    import duckdb

    con = duckdb.connect()
    con.register("stats", stats)
    con.register("meta", meta)
    dim_rows = con.execute("""SELECT s.symbol, m.name, m.sector, m.exchange, m.currency, s.first_date,
                                     s.last_date, s.trading_days
                              FROM stats s LEFT JOIN meta m USING (symbol) ORDER BY s.symbol""").to_arrow_table()

    features = ctx.sql(FEATURES_SQL.format(silver=_t(SILVER)))
    n_silver = int(stats["trading_days"].to_numpy().sum()) if stats.num_rows else 0
    if not ctx.quality(
        FEATURES, "one feature row per silver row", features.num_rows == n_silver, features.num_rows, n_silver
    ):
        raise DataQualityError("feature row count mismatch")
    validate(ctx, FEATURES, GOLD_FEATURES_CONTRACT, features)
    # Write only after every Gold check passed, so a failed run leaves Gold untouched.
    dim.overwrite(conform(dim_rows, dim), snapshot_properties={"olh.run_id": ctx.run_id})
    feats.overwrite(conform(features, feats), snapshot_properties={"olh.run_id": ctx.run_id})
    feats = ctx.catalog.load_table(FEATURES)
    ctx.lineage([SILVER], [FEATURES, DIM_SYMBOL])
    return StepOutcome(rows_in=n_silver, rows_out=features.num_rows, snapshot_id=feats.current_snapshot().snapshot_id)


pipeline = Pipeline(
    name="markets_medallion",
    title="Markets: Bronze → Silver → Gold",
    description="Ingests synthetic daily OHLCV bars, validates and de-duplicates them into Silver, "
    "and builds reusable Gold features (returns, volatility, momentum, cross-sectional ranks).",
    domain="markets",
    params=[
        Param("start_date", "date", "2024-01-01", "First trading date to ingest (inclusive)"),
        Param("end_date", "date", "2024-06-28", "Last trading date to ingest (inclusive)"),
        Param("symbols", "integer", 20, "Number of synthetic symbols"),
        Param("seed", "integer", 42, "Random seed (deterministic output)"),
        Param("inject_errors", "boolean", True, "Inject duplicate/invalid rows to exercise validation"),
    ],
    steps=[
        Step(
            "ingest_bronze",
            "Generate the source batch and append it to Bronze",
            ingest_bronze,
            inputs=[SOURCE],
            outputs=[BRONZE],
        ),
        Step(
            "refine_silver",
            "Validate, quarantine, de-duplicate and upsert into Silver",
            refine_silver,
            inputs=[BRONZE],
            outputs=[SILVER, REJECTS],
        ),
        Step(
            "build_gold",
            "Build the symbol dimension and daily feature table",
            build_gold,
            inputs=[SILVER],
            outputs=[FEATURES, DIM_SYMBOL],
        ),
    ],
)
