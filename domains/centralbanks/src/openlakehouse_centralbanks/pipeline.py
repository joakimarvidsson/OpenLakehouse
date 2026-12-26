"""Central banks medallion pipeline: policy rates, inflation and house prices of the Bank for International Settlements
(BIS) → Bronze → Silver → Gold (ADR-0137, ADR-0144).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_central_banks.statistics_raw``  the files as delivered, as text, one set for each edition of a file
* ``brz_central_banks.notes_raw``       what the BIS writes about the rate of each country
* ``slv_central_banks.observations``    one checked value for each figure, country and day or month
* ``slv_central_banks.areas``           countries, as the newest editions describe them
* ``slv_central_banks.rejects``         rows that were set aside, with the reason
* ``gld_central_banks.dim_country``     location dimension: name, central bank, euro since, what its rate is
* ``gld_central_banks.fct_rate_change`` one row for each time that a rate changed: raise or cut, and by how much
* ``gld_central_banks.fct_country_month`` policy rate, inflation and the difference, for each country and month
* ``gld_central_banks.fct_country_quarter`` house prices of each country and quarter, also after inflation
"""

from __future__ import annotations

import datetime as dt
from typing import Any

import duckdb
import pyarrow as pa
from openlakehouse.config import get_settings
from openlakehouse.lakehouse.tables import conform, ensure_namespace, ensure_table
from openlakehouse.pipelines.base import (
    DataQualityError,
    Headline,
    Join,
    Pipeline,
    Refresh,
    Step,
    StepContext,
    StepOutcome,
)
from openlakehouse.quality import validate
from pyiceberg.schema import Schema
from pyiceberg.types import (
    BooleanType,
    DateType,
    DoubleType,
    LongType,
    NestedField,
    StringType,
    TimestamptzType,
)

from . import source
from .countries import EURO_AREA, EURO_SINCE, ISO3
from .rules import CHANGE_CONTRACT, MONTH_CONTRACT, QUARTER_CONTRACT, SILVER_CONTRACT
from .transforms import AREAS_SQL, CHANGE_SQL, CHECKS_SQL, DIM_COUNTRY_SQL, MONTH_SQL, QUARTER_SQL, SILVER_SQL

BRONZE = "brz_central_banks.statistics_raw"
NOTES = "brz_central_banks.notes_raw"
SILVER = "slv_central_banks.observations"
AREAS = "slv_central_banks.areas"
REJECTS = "slv_central_banks.rejects"
DIM_COUNTRY = "gld_central_banks.dim_country"
CHANGE = "gld_central_banks.fct_rate_change"
MONTH = "gld_central_banks.fct_country_month"
QUARTER = "gld_central_banks.fct_country_quarter"
SOURCE = "https://data.bis.org/topics/CBPOL"
CREDIT = "Source: Bank for International Settlements, data.bis.org"

Column = tuple[str, Any, str]
_META: list[Column] = [
    ("_batch_id", StringType(), "Pipeline run that loaded it"),
    ("_ingested_at", TimestamptzType(), "When it was loaded (UTC)"),
]
_CODE: Column = (
    "country_code",
    StringType(),
    f"ISO code of three letters, such as SWE, or {EURO_AREA} for the euro area. Joins to dim_country",
)


def _schema(columns: list[Column], key: int = 0) -> Schema:
    """The first ``key`` columns are required and identify a row."""
    return Schema(
        *[NestedField(i, name, kind, required=i <= key, doc=doc) for i, (name, kind, doc) in enumerate(columns, 1)],
        identifier_field_ids=list(range(1, key + 1)),
    )


BRONZE_SCHEMA = _schema(
    [
        ("dataset", StringType(), "policy_rates, consumer_prices or house_prices"),
        *((c, StringType(), "As delivered") for c in (*source.COLUMNS, *source.PRICE_KIND)),
        ("edition", StringType(), "Digest of the file"),
        *_META,
    ]
)
NOTES_SCHEMA = _schema(
    [
        ("area", StringType(), "Country as delivered"),
        *((c, StringType(), "As delivered") for c in source.NOTES),
        *_META,
    ]
)
SILVER_SCHEMA = _schema(
    [
        ("item", StringType(), "What the value is, such as policy_rate_day, inflation or house_index: never mix them"),
        _CODE,
        ("period_start", DateType(), "The day, or the first day of the month or quarter"),
        ("value", DoubleType(), "Percent per year, or an index with 2010 = 100 for price_index and house_index"),
        *_META,
    ],
    key=3,
)
_ABOUT: list[Column] = [
    _CODE,
    ("country_name", StringType(), "Name in English"),
    ("iso2", StringType(), "Code of two letters, as the BIS writes it. XM is the euro area"),
    ("is_group", BooleanType(), "The euro area or the world, not a country"),
]
_BANK: list[Column] = [
    ("central_bank", StringType(), "Who publishes the rate"),
    ("rate_description", StringType(), "Which rate it is, and since when: it changed over the years"),
]
AREAS_SCHEMA = _schema([*_ABOUT, *_BANK, *_META], key=1)
REJECTS_SCHEMA = _schema(
    [
        ("dataset", StringType(), "policy_rates, consumer_prices or house_prices"),
        ("area", StringType(), "Country as delivered"),
        ("period", StringType(), "Period as delivered"),
        ("value", StringType(), "Value as delivered"),
        ("reason", StringType(), "Why it was set aside"),
        *_META,
    ]
)
_JOIN = "Join dim_country on country_code"
GOLD: dict[str, tuple[Schema, str]] = {
    DIM_COUNTRY: (
        _schema(
            [
                *_ABOUT,
                ("euro_since", DateType(), "When the country took the euro. Empty: it has its own currency"),
                (
                    "rate_country_code",
                    StringType(),
                    f"Whose policy rate counts today: {EURO_AREA} for countries with the euro, else the country's own. "
                    "Empty: no rate is known",
                ),
                *_BANK,
                ("first_rate_day", DateType(), "First day with a rate of its own"),
                ("last_rate_day", DateType(), "Last day with a rate of its own"),
                ("first_inflation_month", DateType(), "First month with inflation"),
                ("last_inflation_month", DateType(), "Last month with inflation"),
                ("first_house_quarter", DateType(), "Last day of the first quarter with house prices"),
                ("last_house_quarter", DateType(), "Last day of the newest quarter with house prices"),
            ],
            key=1,
        ),
        f"Countries, their central banks and since when they have the euro. Join on country_code. {CREDIT}",
    ),
    CHANGE: (
        _schema(
            [
                _CODE,
                ("changed_on", DateType(), "First day with the new rate"),
                ("rate_pct", DoubleType(), "The new policy rate, percent per year"),
                ("previous_rate_pct", DoubleType(), "The rate before, percent per year"),
                ("change_points", DoubleType(), "New minus old, in percentage points: 0.25 is a quarter of a point"),
                ("direction", StringType(), "raise or cut"),
                ("days_since_change", LongType(), "Days since the rate changed last. Empty: the first change"),
            ],
            key=2,
        ),
        f"Each time that a policy rate changed. Countries with the euro are under {EURO_AREA}. In early years many "
        f"rates were market rates, which move every day. {_JOIN}. {CREDIT}; changes are calculated here",
    ),
    MONTH: (
        _schema(
            [
                _CODE,
                ("month", DateType(), "First day of the month"),
                ("policy_rate_pct", DoubleType(), "Policy rate at the end of the month, or now, percent per year"),
                ("is_euro_rate", BooleanType(), "It is the rate of the euro area, because the country has the euro"),
                ("rate_change_1y_points", DoubleType(), "Change of the rate since a year before, percentage points"),
                ("inflation_pct", DoubleType(), "Consumer prices compared with a year before, %"),
                ("real_rate_pct", DoubleType(), "Policy rate minus inflation: below 0, money loses value"),
                ("price_index_2010", DoubleType(), "Consumer prices, 2010 = 100"),
            ],
            key=2,
        ),
        f"Policy rate and inflation of each country and month. Inflation comes later than the rate. {_JOIN}. {CREDIT}; "
        "real rates and changes are calculated here",
    ),
    QUARTER: (
        _schema(
            [
                _CODE,
                ("quarter_end", DateType(), "Last day of the quarter"),
                ("price_index_2010", DoubleType(), "House prices, 2010 = 100. No money, so do not compare levels"),
                ("change_1y_pct", DoubleType(), "House prices compared with a year before, %"),
                ("real_price_index_2010", DoubleType(), "House prices after inflation, 2010 = 100"),
                ("real_change_1y_pct", DoubleType(), "House prices after inflation compared with a year before, %"),
                ("real_below_peak_pct", DoubleType(), "After inflation, compared with the highest quarter so far, %"),
            ],
            key=2,
        ),
        f"House prices of 57 countries, the euro area and the world by quarter, some since 1970. {_JOIN}. {CREDIT}; "
        "the distance to the highest quarter is calculated here",
    ),
}


def _t(ident: str) -> str:
    return f"lakehouse.{ident}"


# ---------------------------------------------------------------------------------------------- steps
def ingest(ctx: StepContext, transport: Any = None, wait_s: float = 1.0) -> StepOutcome:
    ensure_namespace(ctx.catalog, "brz_central_banks", {"comment": f"Bronze: rates and prices as delivered. {CREDIT}"})
    tbl = ensure_table(ctx.catalog, BRONZE, BRONZE_SCHEMA, properties={"comment": f"As delivered. {CREDIT}"})
    about = ensure_table(ctx.catalog, NOTES, NOTES_SCHEMA, properties={"comment": f"Notes on the rates. {CREDIT}"})
    known = {
        r["dataset"]: r["edition"]
        for r in ctx.sql(
            f"SELECT dataset, arg_max(edition, _ingested_at) AS edition FROM {_t(BRONZE)} GROUP BY 1"  # noqa: S608
        ).to_pylist()
    }
    url, new, notes = get_settings().bis_url.rstrip("/"), {}, None
    with source.client(transport) as http:
        for name in source.FILES:
            digest, rows, said = source.fetch(http, url, name, wait_s)
            if not ctx.quality(BRONZE, f"{name} has rows", rows.num_rows > 0, rows.num_rows, "> 0"):
                raise DataQualityError(f"the file {name} of the BIS has no rows")
            if known.get(name) != digest:
                n = rows.num_rows
                rows = rows.append_column("edition", pa.repeat(digest, n)).add_column(0, "dataset", pa.repeat(name, n))
                new[name] = rows
                notes = said if name == "policy_rates" else notes
    if not new:
        ctx.log("These editions are loaded already")
        return StepOutcome(rows_in=0, rows_out=0, message="these editions are loaded already")
    now = pa.scalar(dt.datetime.now(dt.UTC), pa.timestamp("us", tz="UTC"))

    def stamped(data: pa.Table) -> pa.Table:
        n = data.num_rows
        return data.append_column("_batch_id", pa.repeat(ctx.run_id, n)).append_column(
            "_ingested_at", pa.repeat(now, n)
        )

    if notes is not None:  # before the rows, so that a run that stops in between is done again
        about.overwrite(conform(stamped(notes), about), snapshot_properties={"olh.run_id": ctx.run_id})
    data = pa.concat_tables(new.values(), promote_options="default")  # only house prices have price_kind
    tbl.append(conform(stamped(data), tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SOURCE], [BRONZE, NOTES])
    return StepOutcome(rows_in=data.num_rows, rows_out=data.num_rows, message=f"{data.num_rows} rows: {', '.join(new)}")


def _connect() -> duckdb.DuckDBPyConnection:
    """DuckDB with the countries that we know."""
    con = duckdb.connect()
    con.register("countries", pa.table({"iso2": list(ISO3), "iso3": list(ISO3.values())}))
    con.register("euro", pa.table({"country_code": list(EURO_SINCE), "euro_since": list(EURO_SINCE.values())}))
    return con


def refine(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "slv_central_banks", {"comment": f"Silver: checked rates and prices. {CREDIT}"})
    tbl = ensure_table(ctx.catalog, SILVER, SILVER_SCHEMA, properties={"comment": f"Checked values. {CREDIT}"})
    areas = ensure_table(ctx.catalog, AREAS, AREAS_SCHEMA, properties={"comment": f"Countries. {CREDIT}"})
    rejects = ensure_table(
        ctx.catalog, REJECTS, REJECTS_SCHEMA, properties={"comment": "Rows of the newest editions that were set aside"}
    )
    con = _connect()
    con.register("notes", ctx.sql(f"SELECT * FROM {_t(NOTES)}"))
    # Prices of each year follow from those of the months. 4T and 5R are groups of countries without a code.
    newest = f"SELECT dataset, max(_ingested_at) FROM {_t(BRONZE)} GROUP BY 1"  # noqa: S608
    con.register(
        "batch",
        ctx.sql(
            f"SELECT * FROM {_t(BRONZE)} WHERE (dataset, _ingested_at) IN ({newest}) "  # noqa: S608
            "AND frequency NOT LIKE 'A:%' AND left(area, 2) NOT IN ('4T', '5R')"
        ),
    )
    con.execute(f"CREATE TABLE sorted AS {SILVER_SQL}")
    good = con.sql(
        "SELECT item, country_code, period_start, value, _batch_id, _ingested_at FROM sorted "
        "WHERE reason IS NULL ORDER BY 1, 2, 3"
    ).to_arrow_table()
    bad = con.sql(
        "SELECT dataset, area, period, raw_value AS value, reason, _batch_id, _ingested_at "
        "FROM sorted WHERE reason IS NOT NULL ORDER BY 1, 2, 3"
    ).to_arrow_table()
    n = good.num_rows + bad.num_rows
    before = ctx.sql(f"SELECT count(*) AS n FROM {_t(SILVER)}").to_pylist()[0]["n"]
    checks = [
        ctx.quality(SILVER, "less than 5% of the rows set aside", bad.num_rows < 0.05 * n, bad.num_rows, f"of {n}"),
        ctx.quality(SILVER, "no values got lost", good.num_rows >= 0.95 * before, good.num_rows, f"about {before}"),
    ]
    if not all(checks):
        raise DataQualityError(f"{bad.num_rows} of {n} rows broke a rule, and {before} were there before")
    if bad.num_rows:
        ctx.log(f"Set {bad.num_rows} rows aside in {REJECTS}", "WARN")
    validate(ctx, SILVER, SILVER_CONTRACT, good)
    for table, data in (
        (rejects, bad),
        (areas, con.sql(f"{AREAS_SQL} ORDER BY 1").to_arrow_table()),
        (tbl, good),
    ):
        table.overwrite(conform(data, table), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([BRONZE, NOTES], [SILVER, AREAS, REJECTS])
    return StepOutcome(rows_in=n, rows_out=good.num_rows, message=f"{good.num_rows} values, {bad.num_rows} set aside")


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_central_banks", {"comment": f"Gold: policy rates and inflation. {CREDIT}"})
    con = _connect()
    con.register("observations", ctx.sql(f"SELECT * FROM {_t(SILVER)}"))
    con.register("areas", ctx.sql(f"SELECT * FROM {_t(AREAS)}"))
    built = {
        DIM_COUNTRY: con.sql(f"{DIM_COUNTRY_SQL} ORDER BY country_code").to_arrow_table(),
        CHANGE: con.sql(f"{CHANGE_SQL} ORDER BY 1, 2").to_arrow_table(),
        MONTH: con.sql(f"{MONTH_SQL} ORDER BY 1, 2").to_arrow_table(),
        QUARTER: con.sql(f"{QUARTER_SQL} ORDER BY 1, 2").to_arrow_table(),
    }
    values, countries = con.execute("SELECT count(*), count(DISTINCT country_code) FROM observations").fetchall()[0]
    ((months, rates_off, prices, prices_off, houses, houses_off),) = con.execute(CHECKS_SQL).fetchall()
    checks = [
        ctx.quality(
            DIM_COUNTRY, "every country is there", built[DIM_COUNTRY].num_rows == countries, built[DIM_COUNTRY].num_rows
        ),
        ctx.quality(
            MONTH,
            "the last day of a month has the BIS's own rate of the month",
            months > 0 and rates_off <= 0.005 * months,
            f"{rates_off} of {months} differ",
            "at most 0.5%",
        ),
        ctx.quality(
            MONTH,
            "inflation is what the price index changed by",
            prices > 0 and prices_off <= 0.01 * prices,
            f"{prices_off} of {prices} differ",
            "at most 1%",
        ),
        ctx.quality(
            QUARTER,
            "the change of house prices is that of their index",
            houses > 0 and houses_off <= 0.01 * houses,
            f"{houses_off} of {houses} differ",
            "at most 1%",
        ),
    ]
    if not all(checks):
        raise DataQualityError("the rates, the prices and the BIS's own figures do not fit together")
    validate(ctx, CHANGE, CHANGE_CONTRACT, built[CHANGE])
    validate(ctx, MONTH, MONTH_CONTRACT, built[MONTH])
    validate(ctx, QUARTER, QUARTER_CONTRACT, built[QUARTER])
    # Only after every check: a run that fails leaves Gold as it was. The dimension goes first, so that no fact is
    # without its country in between.
    for ident, data in built.items():
        schema, comment = GOLD[ident]
        tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": comment})
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SILVER, AREAS], list(built))
    return StepOutcome(
        rows_in=values,
        rows_out=sum(built[t].num_rows for t in (CHANGE, MONTH, QUARTER)),
        snapshot_id=ctx.catalog.load_table(MONTH).current_snapshot().snapshot_id,
        message=f"{countries} countries, {built[CHANGE].num_rows} changes of a rate, {built[MONTH].num_rows} months, "
        f"{built[QUARTER].num_rows} quarters of house prices",
    )


pipeline = Pipeline(
    name="central_banks_medallion",
    title="Central banks: Bronze → Silver → Gold",
    description="Loads the policy rates of 49 central banks, by day, the inflation of 63 countries, by month, and "
    "the house prices of 57, by quarter, from the Bank for International Settlements, and builds a location dimension "
    "of countries, every raise and cut of a rate, rate and inflation by month, and house prices in Gold.",
    domain="centralbanks",
    example="Which central banks raised their interest rate this year?",
    refresh=Refresh("20 8 * * 3"),
    headlines=(
        Headline(
            "Interest rate of the US central bank",
            "gld_central_banks.fct_country_month",
            "policy_rate_pct",
            "month",
            "%",
            "country_code = 'USA'",
            digits=2,
        ),
        Headline(
            "Interest rate of the central bank of Japan",
            "gld_central_banks.fct_country_month",
            "policy_rate_pct",
            "month",
            "%",
            "country_code = 'JPN'",
            digits=2,
        ),
    ),
    joins=(
        Join(CHANGE, DIM_COUNTRY, "country_code"),
        Join(MONTH, DIM_COUNTRY, "country_code"),
        Join(QUARTER, DIM_COUNTRY, "country_code"),
        Join(DIM_COUNTRY, "gld_countries.dim_country", "country_code"),
    ),
    topics=(
        "central bank",
        "policy rate",
        "key rate",
        "base rate",
        "rate hike",
        "rate cut",
        "real interest rate",
        "monetary policy",
        "federal reserve",
        "bank of england",
        "bank of japan",
        "riksbank",
        "house prices by country",
        "house prices of countries",
        "house prices in europe",
        "house prices in the world",
    ),
    steps=[
        Step("ingest", "Download the files and append new editions", ingest, [SOURCE], [BRONZE, NOTES]),
        Step("refine", "Check each value, set bad ones aside", refine, [BRONZE, NOTES], [SILVER, AREAS, REJECTS]),
        Step(
            "build_gold",
            "Build the countries, the changes, the months and the quarters",
            build_gold,
            [SILVER, AREAS],
            [DIM_COUNTRY, CHANGE, MONTH, QUARTER],
        ),
    ],
)
