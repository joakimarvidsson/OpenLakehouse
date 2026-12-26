"""Markets medallion pipeline: daily exchange rates of the European Central Bank → Bronze → Silver → Gold (ADR-0116).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_markets.ohlcv_raw``        rates as delivered, as text, with ingestion metadata (append-only)
* ``slv_markets.ohlcv_daily``      checked rates, one row for each symbol and day
* ``slv_markets.ohlcv_rejects``    rows that were set aside, with the reason
* ``gld_markets.dim_symbol``       what each symbol is: name, currency, region
* ``gld_markets.fct_daily_features`` reusable daily features of each symbol (returns, volatility, momentum…)

A symbol such as EURUSD is the price of one euro in US dollars. The table names are older than this source, which
has one rate a day and so no open, high, low or volume.

Silver keeps a watermark (``olh.watermark.bronze_ingested_at``) in its table properties and only reads Bronze rows that
arrived after it. Loading the same days again gives the same Silver and Gold; Gold is rebuilt from Silver.

Before version 1.18 this pipeline made up its prices. The first run removes those rows: see ``remove_generated``.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

import duckdb
import pyarrow as pa
import pyarrow.compute as pc
from openlakehouse.config import get_settings
from openlakehouse.lakehouse.tables import conform, ensure_namespace, ensure_table, set_properties
from openlakehouse.pipelines.base import (
    DataQualityError,
    Headline,
    Join,
    Param,
    Pipeline,
    Refresh,
    Step,
    StepContext,
    StepOutcome,
)
from openlakehouse.quality import validate
from pyiceberg.expressions import And, EqualTo, GreaterThanOrEqual, In, LessThanOrEqual
from pyiceberg.partitioning import PartitionField, PartitionSpec
from pyiceberg.schema import Schema
from pyiceberg.transforms import MonthTransform
from pyiceberg.types import DateType, DoubleType, LongType, NestedField, StringType, TimestamptzType

from . import source
from .currencies import CURRENCIES
from .rules import GOLD_FEATURES_CONTRACT, SILVER_CONTRACT

BRONZE = "brz_markets.ohlcv_raw"
SILVER = "slv_markets.ohlcv_daily"
REJECTS = "slv_markets.ohlcv_rejects"
DIM_SYMBOL = "gld_markets.dim_symbol"
FEATURES = "gld_markets.fct_daily_features"
SOURCE = "https://data-api.ecb.europa.eu/service/data/EXR"
CREDIT = "Source: European Central Bank, euro foreign exchange reference rates"
GENERATED = "synthetic://markets/ohlcv"  # the source of the rows that versions before 1.18 made up
WATERMARK = "olh.watermark.bronze_ingested_at"

BRONZE_SCHEMA = Schema(
    NestedField(1, "symbol", StringType(), required=False, doc="EUR and the currency, such as EURUSD"),
    NestedField(2, "date", StringType(), required=False, doc="Day as delivered"),
    NestedField(3, "value", StringType(), required=False, doc="Rate as delivered: units of the currency for one euro"),
    NestedField(4, "status", StringType(), required=False, doc="Status as delivered. A: normal, H: holiday, no rate"),
    NestedField(5, "currency", StringType(), required=False, doc="ISO code of the currency"),
    NestedField(6, "_source", StringType(), required=False, doc="Source URI"),
    NestedField(7, "_batch_id", StringType(), required=False, doc="Pipeline run that ingested the row"),
    NestedField(8, "_ingested_at", TimestamptzType(), required=False, doc="Ingestion timestamp (UTC)"),
)

SILVER_SCHEMA = Schema(
    NestedField(1, "symbol", StringType(), required=True, doc="EUR and the currency, such as EURUSD"),
    NestedField(2, "trade_date", DateType(), required=True, doc="Day of the rate, a working day of the euro area"),
    NestedField(3, "close", DoubleType(), required=True, doc="Price of one euro in the currency, at about 14:15 CET"),
    NestedField(4, "currency", StringType(), required=True, doc="ISO code of the currency"),
    NestedField(5, "_batch_id", StringType(), required=False, doc="Pipeline run that last wrote the row"),
    NestedField(6, "_ingested_at", TimestamptzType(), required=False, doc="Bronze ingestion time"),
    identifier_field_ids=[1, 2],
)
SILVER_SPEC = PartitionSpec(PartitionField(source_id=2, field_id=1000, transform=MonthTransform(), name="trade_month"))

REJECTS_SCHEMA = Schema(
    *[NestedField(f.field_id, f.name, f.field_type, required=False, doc=f.doc) for f in BRONZE_SCHEMA.fields],
    NestedField(9, "_reject_reason", StringType(), required=False, doc="Why the row was set aside"),
)

DIM_SCHEMA = Schema(
    NestedField(1, "symbol", StringType(), required=True, doc="The key that fct_daily_features joins to"),
    NestedField(2, "name", StringType(), required=False, doc="Name of the currency"),
    NestedField(3, "region", StringType(), required=False, doc="Part of the world where the currency is from"),
    NestedField(4, "currency", StringType(), required=False, doc="ISO code of the currency that the price is in"),
    NestedField(5, "base_currency", StringType(), required=False, doc="ISO code of the currency that is priced: EUR"),
    NestedField(6, "first_date", DateType(), required=False, doc="First day with a rate"),
    NestedField(7, "last_date", DateType(), required=False, doc="Last day with a rate"),
    NestedField(8, "trading_days", LongType(), required=False, doc="Days with a rate"),
)

FEATURES_SCHEMA = Schema(
    NestedField(1, "symbol", StringType(), required=True),
    NestedField(2, "trade_date", DateType(), required=True),
    NestedField(3, "close", DoubleType(), required=False, doc="Price of one euro in the currency"),
    NestedField(4, "ret_1d", DoubleType(), required=False, doc="Simple 1-day return"),
    NestedField(5, "ret_5d", DoubleType(), required=False, doc="Simple 5-day return"),
    NestedField(6, "ret_20d", DoubleType(), required=False, doc="Simple 20-day return"),
    NestedField(7, "vol_20d", DoubleType(), required=False, doc="20-day stdev of daily log returns"),
    NestedField(8, "sma_ratio_5_20", DoubleType(), required=False, doc="SMA(5)/SMA(20) - 1"),
    NestedField(
        9,
        "ret_1d_xs_rank",
        DoubleType(),
        required=False,
        doc="Cross-sectional percentile rank of ret_1d on the date (0..1)",
    ),
    NestedField(
        10,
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


def wanted(p: dict[str, Any]) -> list[str]:
    n = int(p["symbols"])
    if n < 1:
        raise ValueError("symbols must be at least 1")
    return list(CURRENCIES)[:n]


def period(p: dict[str, Any], today: dt.date | None = None) -> tuple[dt.date, dt.date]:
    end = dt.date.fromisoformat(p["end_date"]) if p.get("end_date") else (today or dt.datetime.now(dt.UTC).date())
    if int(p["days"]) < 1:
        raise ValueError("days must be at least 1")
    start = dt.date.fromisoformat(p["start_date"]) if p.get("start_date") else end - dt.timedelta(days=p["days"] - 1)
    if end < start:
        raise ValueError("end must be >= start")
    return start, end


def remove_generated(ctx: StepContext) -> int:
    """Delete the prices that versions before 1.18 made up. Bronze says where each row is from. Silver does not, so
    there it is the symbols: SYN, three letters and a number. The tables keep their earlier versions as usual, and Gold
    is rebuilt from Silver in the same run."""
    removed = 0
    for ident in (BRONZE, REJECTS):
        if ctx.catalog.table_exists(ident):
            n = ctx.sql(f"SELECT count(*) AS n FROM {_t(ident)} WHERE _source = '{GENERATED}'")["n"][0].as_py()
            if n:
                ctx.catalog.load_table(ident).delete(EqualTo("_source", GENERATED))
                removed += n
    if ctx.catalog.table_exists(SILVER):
        found = ctx.sql(
            f"SELECT symbol, count(*) AS n FROM {_t(SILVER)} "
            "WHERE regexp_full_match(symbol, 'SYN[A-Z]{3}[0-9]{2,}') GROUP BY symbol"
        ).to_pylist()
        if found:
            ctx.catalog.load_table(SILVER).delete(In("symbol", [r["symbol"] for r in found]))
            removed += sum(r["n"] for r in found)
    if removed:
        ctx.log(
            f"Removed {removed} generated rows of an earlier version. Earlier table versions still have them", "WARN"
        )
    return removed


# ---------------------------------------------------------------------------------------------- steps
def ingest_bronze(ctx: StepContext) -> StepOutcome:
    codes, (start, end) = wanted(ctx.params), period(ctx.params)
    ctx.log(f"Asking the European Central Bank for {len(codes)} currencies, {start} to {end}")
    rows = [r for part in source.fetch(get_settings().rates_url, codes, start, end) for r in part]
    if not ctx.quality(BRONZE, "the source has data for this period", bool(rows), len(rows), "> 0"):
        raise DataQualityError(f"The ECB has no rates from {start} to {end}. It sets none on weekends and holidays")
    silent = sorted(set(codes) - {r["currency"] for r in rows})
    ctx.quality(BRONZE, "every currency has rates", not silent, ", ".join(silent) or "all", "all", warn_only=True)

    remove_generated(ctx)
    ensure_namespace(ctx.catalog, "brz_markets", {"comment": f"Bronze: rates as delivered. {CREDIT}"})
    tbl = ensure_table(ctx.catalog, BRONZE, BRONZE_SCHEMA, properties={"comment": f"Rates as delivered. {CREDIT}"})
    now = dt.datetime.now(dt.UTC)
    raw = pa.Table.from_pylist(
        rows, schema=pa.schema([(c, pa.string()) for c in ("symbol", "date", "value", "status", "currency")])
    )
    data = (
        raw.append_column("_source", pa.array([SOURCE] * raw.num_rows))
        .append_column("_batch_id", pa.array([ctx.run_id] * raw.num_rows))
        .append_column("_ingested_at", pa.array([now] * raw.num_rows, pa.timestamp("us", tz="UTC")))
    )
    tbl.append(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    tbl = ctx.catalog.load_table(BRONZE)
    ctx.lineage([SOURCE], [BRONZE])
    return StepOutcome(rows_in=raw.num_rows, rows_out=raw.num_rows, snapshot_id=tbl.current_snapshot().snapshot_id)


CLASSIFY_SQL = """
SELECT * EXCLUDE (rn), CASE
    WHEN symbol IS NULL OR trim(symbol) = '' THEN 'missing symbol'
    WHEN try_cast(date AS DATE) IS NULL THEN 'unparseable date'
    WHEN value IS NULL AND status = 'H' THEN 'no rate: holiday'
    WHEN value IS NULL THEN 'no rate'
    WHEN try_cast(value AS DOUBLE) IS NULL OR NOT isfinite(try_cast(value AS DOUBLE)) THEN 'not a number'
    WHEN try_cast(value AS DOUBLE) <= 0 THEN 'non-positive rate'
    END AS _reject_reason
FROM (SELECT *, row_number() OVER (PARTITION BY symbol, date ORDER BY _ingested_at DESC) AS rn FROM batch)
WHERE rn = 1
"""

GOOD_SQL = """
SELECT upper(trim(symbol)) AS symbol, CAST(date AS DATE) AS trade_date, CAST(value AS DOUBLE) AS close,
       upper(trim(currency)) AS currency, _batch_id, _ingested_at
FROM classified WHERE _reject_reason IS NULL
"""


def refine_silver(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "slv_markets", {"comment": f"Silver: checked daily rates. {CREDIT}"})
    silver = ensure_table(
        ctx.catalog,
        SILVER,
        SILVER_SCHEMA,
        SILVER_SPEC,
        properties={"comment": f"Checked daily rates of the euro. {CREDIT}"},
    )
    # A table of an earlier version has more columns, which this source has no values for.
    unused = [f.name for f in silver.schema().fields if f.required and f.name not in SILVER_SCHEMA.column_names]
    if unused:
        with silver.update_schema() as change:
            for name in unused:
                change.make_column_optional(name)
        silver = ctx.catalog.load_table(SILVER)
    rejects = ensure_table(ctx.catalog, REJECTS, REJECTS_SCHEMA, properties={"comment": "Rows that were set aside"})
    wm = silver.properties.get(WATERMARK)
    batch = ctx.sql(f"SELECT * FROM {_t(BRONZE)}" + (f" WHERE _ingested_at > TIMESTAMPTZ '{wm}'" if wm else ""))
    ctx.log(f"{batch.num_rows} new rows in Bronze (watermark={wm})")
    if batch.num_rows == 0:
        return StepOutcome(rows_in=0, rows_out=0, message="no new bronze rows")

    con = duckdb.connect()
    con.register("batch", batch)
    classified = con.execute(CLASSIFY_SQL).to_arrow_table()
    con.register("classified", classified)
    bad = classified.filter(pc.is_valid(classified["_reject_reason"]))
    good = con.execute(GOOD_SQL).to_arrow_table()
    repeated = batch.num_rows - classified.num_rows
    holidays = pc.sum(pc.equal(bad["_reject_reason"], "no rate: holiday")).as_py() or 0
    rate = (bad.num_rows - holidays) / classified.num_rows
    ctx.quality(SILVER, "duplicate deliveries removed", True, repeated, ">= 0")
    if not ctx.quality(SILVER, "less than 5% of the rows set aside", rate < 0.05, f"{rate:.3%}", "< 5%"):
        raise DataQualityError(
            f"{bad.num_rows} of {classified.num_rows} rows broke a rule, so the source may have changed"
        )
    if good.num_rows == 0:
        raise DataQualityError("no usable rates in the new rows")
    con.register("good", good)
    keys = con.execute("SELECT count(*) - count(DISTINCT (symbol, trade_date)) FROM good").fetchall()[0][0]
    if not ctx.quality(SILVER, "unique (symbol, trade_date)", keys == 0, keys, 0):
        raise DataQualityError("duplicate keys after de-duplication")
    validate(ctx, SILVER, SILVER_CONTRACT, good)

    if bad.num_rows:
        rejects.append(conform(bad, rejects), snapshot_properties={"olh.run_id": ctx.run_id})
        ctx.log(f"Set {bad.num_rows} rows aside in {REJECTS}", "WARN")
    # Replace the loaded days and keep the other symbols of these days, in one commit.
    first, last = pc.min(good["trade_date"]).as_py(), pc.max(good["trade_date"]).as_py()
    con.register(
        "before", ctx.sql(f"SELECT * FROM {_t(SILVER)} WHERE trade_date BETWEEN DATE '{first}' AND DATE '{last}'")
    )
    kept = con.execute("SELECT * FROM before ANTI JOIN good USING (symbol, trade_date)").to_arrow_table()
    silver.overwrite(
        pa.concat_tables([conform(good, silver), conform(kept, silver)]),
        overwrite_filter=And(GreaterThanOrEqual("trade_date", str(first)), LessThanOrEqual("trade_date", str(last))),
        snapshot_properties={"olh.run_id": ctx.run_id},
    )
    # Last: a run that fails before this reads the same Bronze rows again.
    set_properties(ctx.catalog.load_table(SILVER), **{WATERMARK: pc.max(batch["_ingested_at"]).as_py().isoformat()})
    ctx.lineage([BRONZE], [SILVER, REJECTS])
    return StepOutcome(
        rows_in=batch.num_rows,
        rows_out=good.num_rows,
        snapshot_id=ctx.catalog.load_table(SILVER).current_snapshot().snapshot_id,
        message=f"{good.num_rows} rates, {bad.num_rows} set aside, {repeated} duplicates dropped, newest day {last}",
    )


FEATURES_SQL = """
WITH base AS (
    SELECT symbol, trade_date, close,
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
       CASE WHEN ret_1d IS NOT NULL THEN percent_rank() OVER
            (PARTITION BY trade_date, ret_1d IS NULL ORDER BY ret_1d) END AS ret_1d_xs_rank,
       target_ret_fwd_5d
FROM base
ORDER BY symbol, trade_date
"""


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_markets", {"comment": f"Gold: reusable features of daily rates. {CREDIT}"})
    dim = ensure_table(ctx.catalog, DIM_SYMBOL, DIM_SCHEMA, properties={"comment": f"What each symbol is. {CREDIT}"})
    feats = ensure_table(
        ctx.catalog,
        FEATURES,
        FEATURES_SCHEMA,
        FEATURES_SPEC,
        properties={"comment": f"Daily features of each symbol, calculated from the rates. {CREDIT}"},
    )
    stats = ctx.sql(f"""SELECT symbol, min(trade_date) AS first_date, max(trade_date) AS last_date,
                               count(*) AS trading_days FROM {_t(SILVER)} GROUP BY symbol""")
    meta = pa.Table.from_pylist(
        [
            {"symbol": f"EUR{code}", "name": name, "region": region, "currency": code, "base_currency": "EUR"}
            for code, (name, region) in CURRENCIES.items()
        ]
    )
    con = duckdb.connect()
    con.register("stats", stats)
    con.register("meta", meta)
    dim_rows = con.execute("""SELECT s.symbol, m.name, m.region, m.currency, m.base_currency, s.first_date,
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
    description="Loads the euro foreign exchange reference rates of the European Central Bank, checks them, and builds "
    "reusable Gold features (returns, volatility, momentum, ranks across currencies). New rates come at about 16:00 "
    "Central European Time on working days.",
    domain="markets",
    example="Which exchange rates moved the most against the euro in the last month?",
    refresh=Refresh("0 17 * * 1-5", "Europe/Berlin", {"days": 14}),
    headlines=(
        Headline(
            "Euro in US dollars",
            "gld_markets.fct_daily_features",
            "close",
            "trade_date",
            "USD",
            "symbol = 'EURUSD'",
            digits=4,
        ),
    ),
    joins=(Join(FEATURES, DIM_SYMBOL, "symbol"),),
    topics=("exchange rate", "currency rate", "fx", "euro rate", "eur usd", "eurusd", "foreign exchange", "ecb"),
    params=[
        Param("days", "integer", 365, "How many days to load, up to the end date"),
        Param("start_date", "date", None, "First day to load, from 1999-01-04. Empty: as many days as above"),
        Param("end_date", "date", None, "Last day to load. Empty: today"),
        Param("symbols", "integer", len(CURRENCIES), "How many currencies, the most traded ones first"),
    ],
    retired_params=("seed", "inject_errors"),
    steps=[
        Step("ingest_bronze", "Download the rates and append them", ingest_bronze, [SOURCE], [BRONZE]),
        Step("refine_silver", "Check each rate, set bad ones aside", refine_silver, [BRONZE], [SILVER, REJECTS]),
        Step(
            "build_gold",
            "Build the symbol dimension and the daily features",
            build_gold,
            [SILVER],
            [FEATURES, DIM_SYMBOL],
        ),
    ],
)
