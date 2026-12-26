"""Yields medallion pipeline: what government bonds pay in the US and the euro area (ADR-0123, ADR-0126).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_yields.rates_raw``     cells of the Treasury's and the ECB's tables as delivered, as text (append-only)
* ``slv_yields.rates``         one checked rate for each maturity and day
* ``slv_yields.rejects``       cells that were set aside, with the reason
* ``gld_yields.dim_maturity``  every maturity: curve, length, kind of bond
* ``gld_yields.fct_rate_day``  rates and their changes; joins on ``maturity_key``
* ``gld_yields.fct_curve_day`` one row a day: spreads, whether the curve is inverted, and expected inflation

A rate here is the par yield: what a new bond would pay in a year, in percent. The Treasury and
the ECB calculate it slightly differently, so a distance of a few basis points between them means little.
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
from pyiceberg.expressions import And, GreaterThanOrEqual, LessThanOrEqual
from pyiceberg.schema import Schema
from pyiceberg.types import BooleanType, DateType, DoubleType, LongType, NestedField, StringType, TimestamptzType

from . import source
from .rules import FACT_CONTRACT, SILVER_CONTRACT
from .transforms import CURVE_SQL, DIM_SQL, FACT_SQL, SILVER_SQL

BRONZE = "brz_yields.rates_raw"
SILVER = "slv_yields.rates"
REJECTS = "slv_yields.rejects"
DIM_MATURITY = "gld_yields.dim_maturity"
FACT = "gld_yields.fct_rate_day"
CURVE = "gld_yields.fct_curve_day"
SOURCE = "https://home.treasury.gov/resource-center/data-chart-center/interest-rates"
EURO_SOURCE = "https://data-api.ecb.europa.eu/service/data/YC"
CREDIT = (
    "Sources: US Department of the Treasury, daily par yield curve rates; European Central Bank, euro area yield "
    "curves, rounded to 3 decimals"
)
WATERMARK = "olh.watermark.bronze_ingested_at"

Column = tuple[str, Any, str]
_META: list[Column] = [
    ("_batch_id", StringType(), "Pipeline run that loaded it"),
    ("_ingested_at", TimestamptzType(), "When it was loaded (UTC)"),
]


def _schema(columns: list[Column], key: int = 0) -> Schema:
    """The first ``key`` columns are required and identify a row."""
    return Schema(
        *[NestedField(i, name, kind, required=i <= key, doc=doc) for i, (name, kind, doc) in enumerate(columns, 1)],
        identifier_field_ids=list(range(1, key + 1)),
    )


BRONZE_SCHEMA = _schema(
    [
        (
            "curve",
            StringType(),
            "US: nominal, or real for bonds that rise with consumer prices. Euro area: euro_aaa, euro_all",
        ),
        ("rate_date", StringType(), "Day as delivered, such as 12/24/2026"),
        ("maturity", StringType(), "Name of the column as delivered, such as 10 Yr"),
        ("rate", StringType(), "Rate as delivered. Empty: none on this day"),
        ("_source", StringType(), CREDIT),
        *_META,
    ]
)
SILVER_SCHEMA = _schema(
    [
        ("maturity_key", StringType(), "Curve and length, such as nominal_10y or real_5y"),
        ("rate_date", DateType(), "Day of the rate, a working day in the US or the euro area"),
        (
            "curve",
            StringType(),
            "US: nominal, or real for bonds that rise with consumer prices. Euro area: euro_aaa, euro_all",
        ),
        ("months", DoubleType(), "Months until the bond is paid back"),
        ("rate_pct", DoubleType(), "Interest in a year, in percent"),
        *_META,
    ],
    key=2,
)
REJECTS_SCHEMA = _schema(
    [
        ("curve", StringType(), "nominal or real"),
        ("rate_date", StringType(), "Day as delivered"),
        ("maturity", StringType(), "Maturity as delivered"),
        ("rate", StringType(), "Rate as delivered"),
        ("reason", StringType(), "Why it was set aside"),
        *_META,
    ]
)
DIM_SCHEMA = _schema(
    [
        ("maturity_key", StringType(), "The key that fct_rate_day joins to, such as nominal_10y"),
        (
            "curve",
            StringType(),
            "US: nominal, or real for bonds that rise with consumer prices. Euro area: euro_aaa, euro_all",
        ),
        ("months", DoubleType(), "Months until the bond is paid back. Sort by this"),
        ("area", StringType(), "United States or Euro area"),
        ("maturity", StringType(), "In words, such as 10 years"),
        ("kind", StringType(), "US: Bill, Note, Bond or Inflation-protected. Euro area: whose bonds"),
        ("first_date", DateType(), "First loaded day"),
        ("last_date", DateType(), "Last loaded day"),
        ("days", LongType(), "Number of loaded days"),
    ],
    key=1,
)
FACT_SCHEMA = _schema(
    [
        ("maturity_key", StringType(), "Which bond: joins to dim_maturity"),
        ("rate_date", DateType(), "Day of the rate"),
        ("rate_pct", DoubleType(), "Interest in a year, in percent"),
        ("change_1d_bp", DoubleType(), "Change since the working day before, in basis points (100 = 1 point)"),
        ("change_1y_bp", DoubleType(), "Change since a year before, in basis points"),
    ],
    key=2,
)
CURVE_SCHEMA = _schema(
    [
        ("rate_date", DateType(), "Day of the rates, a working day in the US"),
        ("rate_3m", DoubleType(), "Rate for 3 months, in percent"),
        ("rate_2y", DoubleType(), "Rate for 2 years, in percent"),
        ("rate_5y", DoubleType(), "Rate for 5 years, in percent"),
        ("rate_10y", DoubleType(), "Rate for 10 years, in percent"),
        ("rate_30y", DoubleType(), "Rate for 30 years, in percent. None from February 2002 to February 2006"),
        ("real_5y", DoubleType(), "Rate above inflation for 5 years, in percent"),
        ("real_10y", DoubleType(), "Rate above inflation for 10 years, in percent"),
        ("spread_10y_2y_bp", DoubleType(), "rate_10y - rate_2y, in basis points"),
        ("spread_10y_3m_bp", DoubleType(), "rate_10y - rate_3m, in basis points"),
        ("is_inverted", BooleanType(), "Whether 10 years pay less than 2 years"),
        ("expected_inflation_5y", DoubleType(), "rate_5y - real_5y: inflation a year that the market expects, in %"),
        ("expected_inflation_10y", DoubleType(), "rate_10y - real_10y: the same for 10 years"),
        ("euro_2y", DoubleType(), "Rate of euro area governments rated AAA for 2 years, in percent"),
        ("euro_10y", DoubleType(), "Rate of euro area governments rated AAA for 10 years, in percent"),
        ("euro_all_10y", DoubleType(), "Rate of all euro area governments for 10 years, in percent"),
        ("spread_us_euro_10y_bp", DoubleType(), "rate_10y - euro_10y, in basis points"),
        ("spread_euro_credit_10y_bp", DoubleType(), "euro_all_10y - euro_10y: the price of risk in the euro area"),
    ],
    key=1,
)


def _t(ident: str) -> str:
    return f"lakehouse.{ident}"


def this_year() -> int:
    return dt.datetime.now(dt.UTC).year


def check(p: dict[str, Any]) -> None:
    if p.get("from_year") is not None and not source.FIRST_YEAR <= int(p["from_year"]) <= this_year():
        raise ValueError(f"from_year must be from {source.FIRST_YEAR} to {this_year()}")


def first_year(ctx: StepContext, euro: bool = False) -> int:
    """The year that was asked for. Without one, everything at first, and later the year before the newest rate."""
    earliest = source.EURO_FIRST_YEAR if euro else source.FIRST_YEAR
    if ctx.params.get("from_year"):
        return max(int(ctx.params["from_year"]), earliest)
    if ctx.catalog.table_exists(SILVER):
        kind = "LIKE" if euro else "NOT LIKE"
        newest = ctx.sql(f"SELECT max(rate_date) AS d FROM {_t(SILVER)} WHERE curve {kind} 'euro%'")["d"][0].as_py()
        if newest:
            return max(newest.year - 1, earliest)
    return earliest


# ---------------------------------------------------------------------------------------------- steps
def ingest(ctx: StepContext) -> StepOutcome:
    first, last = first_year(ctx), this_year()
    ensure_namespace(ctx.catalog, "brz_yields", {"comment": f"Bronze: rates as delivered. {CREDIT}"})
    tbl = ensure_table(ctx.catalog, BRONZE, BRONZE_SCHEMA, properties={"comment": f"As delivered. {CREDIT}"})
    ctx.log(f"Asking the US Treasury for {first} to {last}")
    rows: list[source.Row] = []
    empty = []
    for curve, year, found in source.fetch(get_settings().treasury_url, first, last):
        rows += found
        if not found and year < last:  # the first working day of this year may be still to come
            empty.append(f"{curve} {year}")
    us = len(rows)
    if ctx.params.get("euro_area", True):
        since = first_year(ctx, euro=True)
        ctx.log(f"Asking the ECB for {since} to {last}")
        for curve, found in source.fetch_euro(get_settings().euro_yields_url, since, last):
            rows += found
            years = {str(r["rate_date"])[:4] for r in found}
            empty += [f"{curve} {y}" for y in range(since, last) if str(y) not in years]
    if not ctx.quality(BRONZE, "every past year has rates", not empty, ", ".join(empty) or "all", "all"):
        raise DataQualityError(f"There are no rates for {', '.join(empty)}, so the source may have changed")
    if not ctx.quality(BRONZE, "the source has rates", bool(rows), len(rows), "> 0"):
        raise DataQualityError(f"There are no rates from {first} to {last}")
    data = pa.Table.from_pylist(rows, schema=pa.schema([(c, pa.string()) for c in source.COLUMNS]))
    now = dt.datetime.now(dt.UTC)
    data = (
        data.append_column("_source", pa.array([SOURCE] * us + [EURO_SOURCE] * (len(rows) - us)))
        .append_column("_batch_id", pa.array([ctx.run_id] * len(rows)))
        .append_column("_ingested_at", pa.array([now] * len(rows), pa.timestamp("us", tz="UTC")))
    )
    tbl.append(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SOURCE, EURO_SOURCE] if len(rows) > us else [SOURCE], [BRONZE])
    return StepOutcome(rows_in=len(rows), rows_out=len(rows), message=f"{first} to {last}, {len(rows)} cells")


def refine(ctx: StepContext) -> StepOutcome:
    """Check the new cells of Bronze and put them into Silver, in place of rates for the same bond and day."""
    ensure_namespace(ctx.catalog, "slv_yields", {"comment": f"Silver: checked rates. {CREDIT}"})
    tbl = ensure_table(ctx.catalog, SILVER, SILVER_SCHEMA, properties={"comment": f"Checked rates. {CREDIT}"})
    rejects = ensure_table(ctx.catalog, REJECTS, REJECTS_SCHEMA, properties={"comment": "Rates that were set aside"})
    wm = tbl.properties.get(WATERMARK)
    batch = ctx.sql(f"SELECT * FROM {_t(BRONZE)}" + (f" WHERE _ingested_at > TIMESTAMPTZ '{wm}'" if wm else ""))
    ctx.log(f"{batch.num_rows} new rows in Bronze (watermark={wm})")
    if batch.num_rows == 0:
        return StepOutcome(rows_in=0, rows_out=0, message="no new bronze rows")
    con = duckdb.connect()
    con.register("batch", batch)
    con.execute(f"CREATE TABLE sorted AS {SILVER_SQL}")
    good = con.sql("SELECT * EXCLUDE (reason, raw_date, raw_maturity, raw_rate) FROM sorted WHERE reason IS NULL")
    good = good.to_arrow_table()
    bad = con.sql(
        "SELECT curve, raw_date AS rate_date, raw_maturity AS maturity, raw_rate AS rate, reason, _batch_id, "
        "_ingested_at FROM sorted WHERE reason IS NOT NULL"
    ).to_arrow_table()
    rate = bad.num_rows / max(good.num_rows + bad.num_rows, 1)
    ok = good.num_rows > 0 and rate < 0.05
    if not ctx.quality(SILVER, "less than 5% of the rates set aside", ok, f"{rate:.3%}", "< 5%"):
        raise DataQualityError(f"{bad.num_rows} of {batch.num_rows} rates broke a rule, so the source may have changed")
    if bad.num_rows:
        rejects.append(conform(bad, rejects), snapshot_properties={"olh.run_id": ctx.run_id})
        ctx.log(f"Set {bad.num_rows} rates aside in {REJECTS}", "WARN")
    validate(ctx, SILVER, SILVER_CONTRACT, good)
    first, last = (f(good["rate_date"]).as_py() for f in (pc.min, pc.max))
    con.register("good", good)
    con.register(
        "before", ctx.sql(f"SELECT * FROM {_t(SILVER)} WHERE rate_date BETWEEN DATE '{first}' AND DATE '{last}'")
    )
    kept = con.sql("SELECT * FROM before ANTI JOIN good USING (maturity_key, rate_date)").to_arrow_table()
    tbl.overwrite(
        pa.concat_tables([conform(good, tbl), conform(kept, tbl)]).sort_by(
            [("maturity_key", "ascending"), ("rate_date", "ascending")]
        ),
        overwrite_filter=And(
            GreaterThanOrEqual("rate_date", first.isoformat()), LessThanOrEqual("rate_date", last.isoformat())
        ),
        snapshot_properties={"olh.run_id": ctx.run_id},
    )
    # Last: a run that fails before this reads the same Bronze rows again.
    set_properties(ctx.catalog.load_table(SILVER), **{WATERMARK: pc.max(batch["_ingested_at"]).as_py().isoformat()})
    ctx.lineage([BRONZE], [SILVER, REJECTS])
    return StepOutcome(
        rows_in=batch.num_rows,
        rows_out=good.num_rows,
        message=f"{good.num_rows} rates, {bad.num_rows} set aside, newest day {last}",
    )


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_yields", {"comment": f"Gold: what government bonds pay. {CREDIT}"})
    dim, fact, curve = (
        ensure_table(ctx.catalog, ident, schema, properties={"comment": f"{what}. {CREDIT}"})
        for ident, schema, what in (
            (DIM_MATURITY, DIM_SCHEMA, "Government bonds of the US and the euro area, and how long they run"),
            (FACT, FACT_SCHEMA, "What each government bond pays, by day. Join dim_maturity on maturity_key"),
            (
                CURVE,
                CURVE_SCHEMA,
                "The US yield curve, one row a day, with spreads, expected inflation and the euro area, calculated",
            ),
        )
    )
    con = duckdb.connect()
    con.register("rates", ctx.sql(f"SELECT * FROM {_t(SILVER)}"))
    n = con.execute("SELECT count(*) FROM rates").fetchall()[0][0]
    facts = con.sql(f"{FACT_SQL} ORDER BY o.maturity_key, o.rate_date").to_arrow_table()
    maturities = con.sql(f"{DIM_SQL} ORDER BY curve, months").to_arrow_table()
    days = con.sql(f"{CURVE_SQL} ORDER BY rate_date").to_arrow_table()
    con.register("facts", facts)
    con.register("dim", maturities)
    lost = con.execute("SELECT count(*) FROM facts ANTI JOIN dim USING (maturity_key)").fetchall()[0][0]
    checks = [
        ctx.quality(FACT, "one row for each checked rate", facts.num_rows == n > 0, facts.num_rows, n),
        ctx.quality(FACT, "every maturity is in dim_maturity", lost == 0, lost, 0),
    ]
    if not all(checks):
        raise DataQualityError("the facts and the maturities do not fit together")
    validate(ctx, FACT, FACT_CONTRACT, facts)
    # Only after every check: a run that fails leaves Gold as it was. The dimension goes first, so that no fact is
    # without its maturity in between.
    for tbl, data in ((dim, maturities), (fact, facts), (curve, days)):
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SILVER], [DIM_MATURITY, FACT, CURVE])
    return StepOutcome(
        rows_in=n,
        rows_out=facts.num_rows,
        snapshot_id=ctx.catalog.load_table(FACT).current_snapshot().snapshot_id,
        message=f"{maturities.num_rows} maturities, {days.num_rows} days",
    )


pipeline = Pipeline(
    name="yields_medallion",
    title="Interest rates: Bronze → Silver → Gold",
    description="Loads what government bonds pay on each working day, in the US since 1990 from the US Treasury and in "
    "the euro area since 2004 from the European Central Bank, and builds a dimension of maturities, the daily rates, "
    "and the yield curve with expected inflation in Gold.",
    domain="yields",
    example="Is the yield curve inverted in the US or in the euro area?",
    refresh=Refresh("0 23 * * 1-5", params={"from_year": None}),
    headlines=(
        Headline(
            "Yield of ten-year US government debt", "gld_yields.fct_curve_day", "rate_10y", "rate_date", "%", digits=2
        ),
        Headline(
            "Yield of thirty-year US government debt",
            "gld_yields.fct_curve_day",
            "rate_30y",
            "rate_date",
            "%",
            digits=2,
        ),
        Headline(
            "Yield of ten-year euro government debt", "gld_yields.fct_curve_day", "euro_10y", "rate_date", "%", digits=2
        ),
    ),
    joins=(Join(FACT, DIM_MATURITY, "maturity_key"),),
    topics=(
        "interest rate",
        "treasury",
        "treasury yield",
        "bond yield",
        "government bond",
        "yield curve",
        "inverted curve",
        "expected inflation",
        "breakeven inflation",
        "t bill",
        "euro area bond",
        "bund",
    ),
    params=[
        Param(
            "from_year",
            "integer",
            None,
            "First year to load, from 1990. Empty: everything on the first run, later the last two years",
        ),
        Param("euro_area", "boolean", True, "Also load the euro area from the European Central Bank"),
    ],
    steps=[
        Step("ingest", "Download the rates and append them", ingest, [SOURCE, EURO_SOURCE], [BRONZE]),
        Step("refine", "Check each rate, set bad ones aside", refine, [BRONZE], [SILVER, REJECTS]),
        Step(
            "build_gold",
            "Build the maturities, the daily rates and the curve",
            build_gold,
            [SILVER],
            [DIM_MATURITY, FACT, CURVE],
        ),
    ],
    validate=check,
)
