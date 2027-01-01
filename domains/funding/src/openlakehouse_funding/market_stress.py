"""How stressed the financial markets are, on each trading day since 2000: the Financial Stress Index of the Office of
Financial Research (OFR) → Bronze → Gold (ADR-0259). Zero is a normal day, above zero more stress than usual.

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_funding.stress_raw``               the file of the OFR as delivered
* ``gld_funding.fct_market_stress_day``    each day with its causes and regions, and how rare such a day is
* ``gld_funding.fct_market_stress_year``   each year with its mean and its worst day
"""

from __future__ import annotations

import csv
import datetime as dt
import io
from typing import Any

import duckdb
import pyarrow as pa
from openlakehouse.config import get_settings
from openlakehouse.lakehouse.tables import conform, ensure_namespace, ensure_table
from openlakehouse.pipelines.base import DataQualityError, Headline, Pipeline, Refresh, Step, StepContext, StepOutcome
from openlakehouse.pipelines.download import SourceError, client, get_text
from openlakehouse.quality import pa as pandera
from openlakehouse.quality import validate
from pyiceberg.types import DateType, DoubleType, IntegerType, StringType

from .pipeline import _META, Column, _schema, _t

BRONZE = "brz_funding.stress_raw"
DAY, YEAR = "gld_funding.fct_market_stress_day", "gld_funding.fct_market_stress_year"
SOURCE = "https://www.financialresearch.gov/financial-stress-index/"
CREDIT = "Source: US Office of Financial Research, OFR Financial Stress Index"
CAUSES = {
    "Credit": "credit",
    "Equity valuation": "shares",
    "Safe assets": "safe_assets",
    "Funding": "funding",
    "Volatility": "volatility",
}
REGIONS = {
    "United States": "united_states",
    "Other advanced economies": "other_advanced",
    "Emerging markets": "emerging",
}
HEADER = ["Date", "OFR FSI", *CAUSES, *REGIONS]
COLUMNS = ["day", "stress", *CAUSES.values(), *REGIONS.values()]
MAX_OFF = 0.01  # the parts are rounded to three digits
MAX_DAYS_OFF = 5

_NUM = DoubleType()
_PARTS: list[Column] = [
    ("credit", _NUM, "Part from credit: what firms pay for debt above what governments pay"),
    ("shares", _NUM, "Part from the prices of shares"),
    ("safe_assets", _NUM, "Part from the flight into safe things such as government debt, gold and the dollar"),
    ("funding", _NUM, "Part from how easily banks get money"),
    ("volatility", _NUM, "Part from how much prices swing"),
    ("united_states", _NUM, "Part from the United States. The three regions add up to stress, too"),
    ("other_advanced", _NUM, "Part from other rich economies"),
    ("emerging", _NUM, "Part from emerging markets"),
]
_STRESS = "Stress in the markets: 0 is a normal day, above 0 more than usual, 29 the worst of 2008"
GOLD = {
    DAY: (
        _schema(
            [
                ("day", DateType(), "Trading day"),
                ("stress", _NUM, _STRESS),
                ("calmer_than_pct", _NUM, "Part of all days since 2000 that had more stress than this one, %"),
                ("stress_rank", IntegerType(), "1 is the day with the most stress since 2000"),
                ("change_1m", _NUM, "Compared with the last day at least a month before. Above 0: more stress now"),
                ("change_1y", _NUM, "Compared with the last day at least a year before"),
                (
                    "main_cause",
                    StringType(),
                    "The part that adds the most stress on that day, such as Credit. Empty when none is above normal",
                ),
                *_PARTS,
            ],
            key=1,
        ),
        "Stress in the financial markets of the world by trading day since 2000, with its causes and regions. The "
        "five causes add up to stress, and so do the three regions. The newest day is about two trading days old, "
        "and the OFR corrects older ones",
    ),
    YEAR: (
        _schema(
            [
                ("year", IntegerType(), "Year. The newest one is not over"),
                ("mean_stress", _NUM, f"Mean of the days. {_STRESS}"),
                ("highest_stress", _NUM, "Stress on the worst day of the year"),
                ("worst_day", DateType(), "The day with the most stress in the year"),
                (
                    "worst_day_cause",
                    StringType(),
                    "The part that added the most stress on that day. Empty when no part was above normal",
                ),
                ("days_above_normal_pct", _NUM, "Days with more stress than normal, % of the days of the year"),
            ],
            key=1,
        ),
        "Stress in the financial markets of the world by year since 2000: mean, worst day, and how many days were "
        "above normal. The financial crisis is 2008, and the pandemic 2020",
    ),
}
_CAUSE = "CASE nullif(greatest(credit, shares, safe_assets, funding, volatility, 0), 0) " + " ".join(
    f"WHEN {column} THEN '{name}'"
    for column, name in {
        "credit": "Credit",
        "shares": "Share prices",
        "safe_assets": "Flight to safety",
        "funding": "Money for banks",
        "volatility": "Swinging prices",
    }.items()
)
DAY_SQL = f"""
WITH d AS (
    SELECT *, {_CAUSE} END AS main_cause, rank() OVER (ORDER BY stress DESC)::INTEGER AS stress_rank,
           round(100.0 * (rank() OVER (ORDER BY stress DESC) - 1) / count(*) OVER (), 1) AS calmer_than_pct
    FROM raw
)
SELECT d.day, d.stress, d.calmer_than_pct, d.stress_rank, round(d.stress - m.stress, 3) AS change_1m,
       round(d.stress - y.stress, 3) AS change_1y, d.main_cause, d.credit, d.shares, d.safe_assets, d.funding,
       d.volatility, d.united_states, d.other_advanced, d.emerging
FROM d
ASOF LEFT JOIN raw m ON d.day - INTERVAL 1 MONTH >= m.day
ASOF LEFT JOIN raw y ON d.day - INTERVAL 1 YEAR >= y.day
ORDER BY d.day
"""
YEAR_SQL = """
SELECT year(day)::INTEGER AS year, round(avg(stress), 3) AS mean_stress, max(stress) AS highest_stress,
       arg_max(day, stress) AS worst_day, arg_max(main_cause, stress) AS worst_day_cause,
       round(100.0 * avg((stress > 0)::INTEGER), 1) AS days_above_normal_pct
FROM days GROUP BY 1 ORDER BY 1
"""
_LEVEL = pandera.Column(float, pandera.Check.in_range(-20, 100), nullable=False)
_PCT = pandera.Column(float, pandera.Check.in_range(0, 100), nullable=False)
CONTRACTS = {
    DAY: pandera.DataFrameSchema(
        {"stress": _LEVEL, "calmer_than_pct": _PCT, "main_cause": pandera.Column(str, nullable=True)}, unique=["day"]
    ),
    YEAR: pandera.DataFrameSchema(
        {"mean_stress": _LEVEL, "highest_stress": _LEVEL, "days_above_normal_pct": _PCT}, unique=["year"]
    ),
}


def read(text: str) -> pa.Table:
    """The file of the OFR: a date, the index and its eight parts."""
    lines = csv.reader(io.StringIO(text.removeprefix("\ufeff")))
    try:
        if (header := next(lines, [])) != HEADER:
            raise ValueError(f"columns {header}")
        # some years of the file have fifteen digits
        rows = [(dt.date.fromisoformat(x[0]), *(round(float(v), 3) for v in x[1:])) for x in lines if x]
        if not rows:
            raise ValueError("no days")
        return pa.table(dict(zip(COLUMNS, zip(*rows, strict=True), strict=True)))
    except (ValueError, IndexError) as e:
        raise SourceError(f"the stress index of the OFR has a format that this pipeline does not know: {e}") from e


def ingest(ctx: StepContext, transport: Any = None, wait_s: float = 1.0) -> StepOutcome:
    """The file has every day since 2000, and corrections of old ones, so it replaces the one before."""
    ensure_namespace(ctx.catalog, "brz_funding", {"comment": f"Bronze: series as delivered. {CREDIT}"})
    schema = _schema([("day", DateType(), "Trading day"), ("stress", _NUM, _STRESS), *_PARTS, *_META], key=1)
    tbl = ensure_table(ctx.catalog, BRONZE, schema, properties={"comment": f"As delivered. {CREDIT}"})
    with client(transport) as http:
        data = read(get_text(http, get_settings().market_stress_url, {}, "the stress index of the OFR", wait_s))
    before = tbl.current_snapshot() and ctx.sql(f"SELECT count(*) AS n FROM {_t(BRONZE)}").to_pylist()[0]["n"]
    if before and not ctx.quality(
        BRONZE, "no days are lost", data.num_rows >= 0.99 * before, data.num_rows, f">= {before}"
    ):
        raise DataQualityError(f"the OFR delivers {data.num_rows} days, and {before} are here")
    con = duckdb.connect()
    con.register("raw", data)
    ((off, days),) = con.sql(
        f"SELECT max(abs(stress - {' - '.join(CAUSES.values())})), "
        f"count(*) FILTER (abs(stress - {' - '.join(REGIONS.values())}) > {MAX_OFF}) FROM raw"
    ).fetchall()
    if not ctx.quality(BRONZE, "the causes add up to the index", off <= MAX_OFF, round(off, 4), MAX_OFF):
        raise DataQualityError(f"the causes of the index are up to {off:.3f} away from it: it may have new ones")
    # the file of the OFR has one such day, 1 November 2018, where the regions are 0.108 short
    if not ctx.quality(
        BRONZE, "the regions add up to the index", days <= MAX_DAYS_OFF, days, f"<= {MAX_DAYS_OFF} days"
    ):
        raise DataQualityError(f"the regions of the index do not add up to it on {days} days: it may have new ones")
    now = pa.scalar(dt.datetime.now(dt.UTC), pa.timestamp("us", tz="UTC"))
    data = data.append_column("_batch_id", pa.repeat(ctx.run_id, data.num_rows))
    data = data.append_column("_ingested_at", pa.repeat(now, data.num_rows))
    tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SOURCE], [BRONZE])
    return StepOutcome(rows_in=data.num_rows, rows_out=data.num_rows, message=f"{data.num_rows:,} days")


def build(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_funding", {"comment": "Gold: hedge funds, funding markets and market stress"})
    con = duckdb.connect()
    con.register("raw", ctx.sql(f"SELECT * EXCLUDE (_batch_id, _ingested_at) FROM {_t(BRONZE)}"))
    con.execute(f"CREATE TABLE days AS {DAY_SQL}")
    ready = {DAY: con.sql("SELECT * FROM days ORDER BY day").to_arrow_table(), YEAR: con.sql(YEAR_SQL).to_arrow_table()}
    for ident, data in ready.items():
        validate(ctx, ident, CONTRACTS[ident], data)
    for ident, data in ready.items():
        schema, comment = GOLD[ident]
        tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": f"{comment}. {CREDIT}"})
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([BRONZE], list(ready))
    last = ready[DAY].slice(ready[DAY].num_rows - 1).to_pylist()[0]
    n = sum(t.num_rows for t in ready.values())
    return StepOutcome(
        rows_in=n,
        rows_out=n,
        snapshot_id=ctx.catalog.load_table(DAY).current_snapshot().snapshot_id,
        message=f"{last['day']}: {last['stress']:.2f}, calmer than {last['calmer_than_pct']:.0f}% of all days",
    )


pipeline = Pipeline(
    name="market_stress_medallion",
    title="Stress in financial markets: Bronze → Gold",
    description="Loads the Financial Stress Index of the US Office of Financial Research: one number for each trading "
    "day since 2000 that says how stressed the markets of the world are, from 33 prices and rates, with its causes "
    "and regions. Builds the days with how rare each one is, and the years with their worst day, in Gold.",
    domain="funding",
    example="How stressed are the financial markets now, compared with 2008?",
    refresh=Refresh("40 22 * * 1-5"),
    headlines=(Headline("Stress in financial markets (0 is normal)", DAY, "stress", "day", "", digits=2),),
    topics=(
        "financial stress",
        "stress in the markets",
        "market stress",
        "stressed are the financial markets",
        "stressed are the markets",
        "financial crisis",
        "calm are the markets",
    ),
    steps=[
        Step("ingest", "Load every day and check that the parts add up", ingest, [SOURCE], [BRONZE]),
        Step("build", "Days with their rank and cause, and years", build, [BRONZE], list(GOLD)),
    ],
)
