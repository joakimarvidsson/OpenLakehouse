"""House prices medallion pipeline: the indexes of the Federal Housing Finance Agency (FHFA) → Bronze → Silver → Gold
(ADR-0143).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_house_prices.index_raw``        the file as delivered, as text, one set for each edition
* ``slv_house_prices.observations``     one checked value for each index, place and month or quarter
* ``slv_house_prices.places``           the country, its divisions, states and cities
* ``slv_house_prices.rejects``          rows that were set aside, with the reason
* ``gld_house_prices.dim_place``        location dimension: name, kind of place, state, division
* ``gld_house_prices.fct_place_quarter`` prices of each place and quarter since 1975
* ``gld_house_prices.fct_place_month``  prices of the country and its divisions by month since 1991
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
from pyiceberg.types import BooleanType, DateType, DoubleType, NestedField, StringType, TimestamptzType

from . import source
from .rules import MONTH_CONTRACT, PLACE_CONTRACT, QUARTER_CONTRACT, SILVER_CONTRACT
from .states import DIVISION_OF
from .transforms import CHECKS_SQL, DIM_PLACE_SQL, MONTH_SQL, PLACES_SQL, QUARTER_SQL, SILVER_SQL

BRONZE = "brz_house_prices.index_raw"
SILVER = "slv_house_prices.observations"
PLACES = "slv_house_prices.places"
REJECTS = "slv_house_prices.rejects"
DIM_PLACE = "gld_house_prices.dim_place"
QUARTER = "gld_house_prices.fct_place_quarter"
MONTH = "gld_house_prices.fct_place_month"
SOURCE = "https://www.fhfa.gov/data/hpi"
CREDIT = "Source: Federal Housing Finance Agency, fhfa.gov"

Column = tuple[str, Any, str]
_META: list[Column] = [
    ("_batch_id", StringType(), "Pipeline run that loaded it"),
    ("_ingested_at", TimestamptzType(), "When it was loaded (UTC)"),
]
_PLACE: Column = (
    "place_code",
    StringType(),
    "USA, a division such as DV_PAC, a state such as CA, or the number of a city such as 41940. Joins to dim_place",
)


def _schema(columns: list[Column], key: int = 0) -> Schema:
    """The first ``key`` columns are required and identify a row."""
    return Schema(
        *[NestedField(i, name, kind, required=i <= key, doc=doc) for i, (name, kind, doc) in enumerate(columns, 1)],
        identifier_field_ids=list(range(1, key + 1)),
    )


BRONZE_SCHEMA = _schema(
    [
        *((c, StringType(), "As delivered") for c in source.COLUMNS),
        ("edition", StringType(), "Digest of the file"),
        *_META,
    ]
)
SILVER_SCHEMA = _schema(
    [
        ("measure", StringType(), "all: sales and appraisals. purchases: only sales. Never mix them"),
        ("frequency", StringType(), "monthly or quarterly. Never mix them"),
        _PLACE,
        ("period_end", DateType(), "Last day of the month or quarter"),
        ("index_value", DoubleType(), "The index as the FHFA has it. Each starts at 100 in another year"),
        ("index_adjusted", DoubleType(), "The same without the seasons. Only for purchases"),
        *_META,
    ],
    key=4,
)
_ABOUT: list[Column] = [
    _PLACE,
    ("place_name", StringType(), "Name, such as California or San Jose-Sunnyvale-Santa Clara, CA"),
    ("kind", StringType(), "country, division, state or metro (a city with its suburbs). Filter on it before you rank"),
    ("state_code", StringType(), "State of two letters. For a city in several states, the first. Empty: larger places"),
    ("state_codes", StringType(), "All states of a city, such as MO, KS"),
    ("division_code", StringType(), "One of the nine divisions of the Census Bureau, such as DV_PAC"),
]
_PART: Column = ("is_part_of_city", BooleanType(), "One of the divisions of a very large city, such as New York")
PLACES_SCHEMA = _schema([*_ABOUT, _PART, *_META], key=1)
REJECTS_SCHEMA = _schema(
    [
        ("level", StringType(), "Kind of place as delivered"),
        ("place_name", StringType(), "Place as delivered"),
        ("year", StringType(), "Year as delivered"),
        ("period", StringType(), "Month or quarter as delivered"),
        ("value", StringType(), "Index as delivered"),
        ("reason", StringType(), "Why it was set aside"),
        *_META,
    ]
)
_JOIN = "Join dim_place on place_code"
GOLD: dict[str, tuple[Schema, str]] = {
    DIM_PLACE: (
        _schema(
            [
                *_ABOUT,
                ("division_name", StringType(), "Name of the division, such as Pacific Division"),
                _PART,
                ("first_quarter", DateType(), "Last day of the first quarter with prices"),
                ("last_quarter", DateType(), "Last day of the newest quarter with prices"),
            ],
            key=1,
        ),
        f"The United States, its divisions, states and cities with house prices. Join on place_code. {CREDIT}",
    ),
    QUARTER: (
        _schema(
            [
                _PLACE,
                ("quarter_end", DateType(), "Last day of the quarter"),
                ("price_index", DoubleType(), "House prices, average of 2000 = 100 for every place. No dollars"),
                ("change_1y_pct", DoubleType(), "House prices compared with a year before, %"),
                ("change_5y_pct", DoubleType(), "House prices compared with five years before, %"),
                ("below_peak_pct", DoubleType(), "Compared with the highest quarter so far, %: 0 is a new high"),
                (
                    "purchases_change_1y_pct",
                    DoubleType(),
                    "The same as change_1y_pct from sales alone, which the FHFA's headlines use. Empty before 1992 and "
                    "for smaller cities",
                ),
            ],
            key=2,
        ),
        "House prices of each place and quarter since 1975, from repeated sales and appraisals of the same "
        f"single-family houses. Few sales before 1985 make small states jump. {_JOIN}. {CREDIT}; "
        "changes and the base are calculated here",
    ),
    MONTH: (
        _schema(
            [
                _PLACE,
                ("month_end", DateType(), "Last day of the month"),
                ("price_index_1991", DoubleType(), "House prices without the seasons, January 1991 = 100"),
                ("change_1m_pct", DoubleType(), "Compared with the month before, %"),
                ("change_1y_pct", DoubleType(), "Compared with a year before, %"),
            ],
            key=2,
        ),
        "House prices by month since 1991, from sales alone, only for the country and its nine divisions. "
        f"{_JOIN}. {CREDIT}; changes are calculated here",
    ),
}


def _t(ident: str) -> str:
    return f"lakehouse.{ident}"


# ---------------------------------------------------------------------------------------------- steps
def ingest(ctx: StepContext, transport: Any = None, wait_s: float = 1.0) -> StepOutcome:
    ensure_namespace(ctx.catalog, "brz_house_prices", {"comment": f"Bronze: house prices as delivered. {CREDIT}"})
    tbl = ensure_table(ctx.catalog, BRONZE, BRONZE_SCHEMA, properties={"comment": f"As delivered. {CREDIT}"})
    newest = ctx.sql(f"SELECT arg_max(edition, _ingested_at) AS edition FROM {_t(BRONZE)}").to_pylist()  # noqa: S608
    with source.client(transport) as http:
        digest, rows = source.fetch(http, get_settings().fhfa_url.rstrip("/"), wait_s)
    n = rows.num_rows
    if not ctx.quality(BRONZE, "the file has rows", n > 0, n, "> 0"):
        raise DataQualityError("the file of the FHFA has no rows")
    if newest and newest[0]["edition"] == digest:
        ctx.log("This edition is loaded already")
        return StepOutcome(rows_in=0, rows_out=0, message="this edition is loaded already")
    now = pa.scalar(dt.datetime.now(dt.UTC), pa.timestamp("us", tz="UTC"))
    for name, value in (("edition", digest), ("_batch_id", ctx.run_id), ("_ingested_at", now)):
        rows = rows.append_column(name, pa.repeat(value, n))
    tbl.append(conform(rows, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SOURCE], [BRONZE])
    return StepOutcome(rows_in=n, rows_out=n, message=f"{n} rows")


def _connect() -> duckdb.DuckDBPyConnection:
    """DuckDB with the states that we know."""
    con = duckdb.connect()
    con.register("divisions", pa.table({"state_code": list(DIVISION_OF), "division_code": list(DIVISION_OF.values())}))
    return con


def refine(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "slv_house_prices", {"comment": f"Silver: checked house prices. {CREDIT}"})
    tbl = ensure_table(ctx.catalog, SILVER, SILVER_SCHEMA, properties={"comment": f"Checked values. {CREDIT}"})
    places = ensure_table(ctx.catalog, PLACES, PLACES_SCHEMA, properties={"comment": f"Places. {CREDIT}"})
    rejects = ensure_table(
        ctx.catalog, REJECTS, REJECTS_SCHEMA, properties={"comment": "Rows of the newest edition that were set aside"}
    )
    con = _connect()
    newest = f"SELECT max(_ingested_at) FROM {_t(BRONZE)}"  # noqa: S608
    con.register("batch", ctx.sql(f"SELECT * FROM {_t(BRONZE)} WHERE _ingested_at = ({newest})"))  # noqa: S608
    con.execute(f"CREATE TABLE sorted AS {SILVER_SQL}")
    good = con.sql(
        "SELECT measure, frequency, place_code, period_end, index_value, index_adjusted, _batch_id, _ingested_at "
        "FROM sorted WHERE reason IS NULL ORDER BY 1, 2, 3, 4"
    ).to_arrow_table()
    bad = con.sql(
        "SELECT level, place_name, year, period, raw_value AS value, reason, _batch_id, _ingested_at "
        "FROM sorted WHERE reason IS NOT NULL ORDER BY 1, 2, 3, 4"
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
        (places, con.sql(f"{PLACES_SQL} ORDER BY 1").to_arrow_table()),
        (tbl, good),
    ):
        table.overwrite(conform(data, table), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([BRONZE], [SILVER, PLACES, REJECTS])
    return StepOutcome(rows_in=n, rows_out=good.num_rows, message=f"{good.num_rows} values, {bad.num_rows} set aside")


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_house_prices", {"comment": f"Gold: US house prices. {CREDIT}"})
    con = _connect()
    con.register("observations", ctx.sql(f"SELECT * FROM {_t(SILVER)}"))
    con.register("places", ctx.sql(f"SELECT * FROM {_t(PLACES)}"))
    con.execute(f"CREATE TABLE quarters AS {QUARTER_SQL}")
    con.execute(f"CREATE TABLE months AS {MONTH_SQL}")
    built = {
        DIM_PLACE: con.sql(f"{DIM_PLACE_SQL} ORDER BY 1").to_arrow_table(),
        QUARTER: con.sql("SELECT * FROM quarters ORDER BY 1, 2").to_arrow_table(),
        MONTH: con.sql("SELECT * FROM months ORDER BY 1, 2").to_arrow_table(),
    }
    ((values, quarters),) = con.execute(
        "SELECT count(*), count_if(measure = 'all' AND frequency = 'quarterly') FROM observations"
    ).fetchall()
    ((inside, outside, same, other),) = con.execute(CHECKS_SQL).fetchall()
    checks = [
        ctx.quality(
            QUARTER, "every quarter is there", built[QUARTER].num_rows == quarters, built[QUARTER].num_rows, quarters
        ),
        ctx.quality(
            QUARTER,
            "the country lies between its divisions",
            inside > 0 and outside <= 0.01 * inside,
            f"{outside} of {inside} quarters do not",
            "at most 1%",
        ),
        ctx.quality(
            MONTH,
            "months and quarters of the country tell the same",
            same > 0 and other <= 0.01 * same,
            f"{other} of {same} quarters differ by more than a point",
            "at most 1%",
        ),
    ]
    if not all(checks):
        raise DataQualityError("the house prices of the country, its divisions and its months do not fit together")
    validate(ctx, DIM_PLACE, PLACE_CONTRACT, built[DIM_PLACE])
    validate(ctx, QUARTER, QUARTER_CONTRACT, built[QUARTER])
    validate(ctx, MONTH, MONTH_CONTRACT, built[MONTH])
    # Only after every check: a run that fails leaves Gold as it was. The dimension goes first, so that no fact is
    # without its place in between.
    for ident, data in built.items():
        schema, comment = GOLD[ident]
        tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": comment})
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SILVER, PLACES], list(built))
    return StepOutcome(
        rows_in=values,
        rows_out=built[QUARTER].num_rows + built[MONTH].num_rows,
        snapshot_id=ctx.catalog.load_table(QUARTER).current_snapshot().snapshot_id,
        message=f"{built[DIM_PLACE].num_rows} places, {built[QUARTER].num_rows} quarters, "
        f"{built[MONTH].num_rows} months",
    )


pipeline = Pipeline(
    name="house_prices_medallion",
    title="US house prices: Bronze → Silver → Gold",
    description="Loads the house price indexes of the Federal Housing Finance Agency, for the United States, every "
    "state and 410 cities by quarter since 1975, and builds a location dimension of places, yearly and five-year "
    "changes and the distance to the highest price in Gold.",
    domain="housing",
    example="In which states did house prices rise most in the last year?",
    refresh=Refresh("40 8 * * 3"),
    headlines=(
        Headline(
            "US house prices, change in a year",
            "gld_house_prices.fct_place_month",
            "change_1y_pct",
            "month_end",
            "%",
            "place_code = 'USA'",
        ),
    ),
    joins=(
        Join(QUARTER, DIM_PLACE, "place_code"),
        Join(MONTH, DIM_PLACE, "place_code"),
        Join(DIM_PLACE, "gld_us_banks.dim_state", "state_code"),
    ),
    topics=(
        "house price",
        "home price",
        "housing market",
        "housing price",
        "price of houses",
        "price of homes",
        "real estate",
        "property price",
        "housing bubble",
    ),
    steps=[
        Step("ingest", "Download the file and append a new edition", ingest, [SOURCE], [BRONZE]),
        Step("refine", "Check each value, set bad ones aside", refine, [BRONZE], [SILVER, PLACES, REJECTS]),
        Step(
            "build_gold",
            "Build the places, the quarters and the months",
            build_gold,
            [SILVER, PLACES],
            [DIM_PLACE, QUARTER, MONTH],
        ),
    ],
)
