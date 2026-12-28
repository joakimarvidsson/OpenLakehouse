"""People, cars and trucks that enter the USA by land from Mexico and Canada → Bronze → Silver → Gold (ADR-0247).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_borders.crossings_raw``     each count by port, month and measure, as delivered
* ``slv_borders.crossing``          typed, one row for each port, month and measure
* ``gld_borders.dim_port``          border crossings (ports of entry) with state, country and place on the map
* ``gld_borders.fct_port``          one row for each port: the last 12 months, the change, and its rank
* ``gld_borders.fct_port_month``    people, cars, trucks, buses and trains by port and month since 1996
* ``gld_borders.fct_border_month``  the same for the whole border with Mexico and with Canada by month
* ``gld_borders.fct_border_year``   and by year, compared with the year before and with 2019
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable
from typing import Any

import duckdb
import pyarrow as pa
from openlakehouse.config import get_settings
from openlakehouse.lakehouse.tables import conform, ensure_namespace, ensure_table
from openlakehouse.pipelines.base import (
    DataQualityError,
    Join,
    Pipeline,
    Refresh,
    Step,
    StepContext,
    StepOutcome,
)
from openlakehouse.pipelines.download import client
from openlakehouse.quality import validate
from pyiceberg.schema import Schema
from pyiceberg.types import (
    BooleanType,
    DateType,
    DoubleType,
    IntegerType,
    LongType,
    NestedField,
    StringType,
    TimestamptzType,
)

from . import rules, source
from . import transforms as sql
from .names import BORDERS, MEASURES, STATE_OF_PORT, STATES

RAW, SILVER = "brz_borders.crossings_raw", "slv_borders.crossing"
PORT, SUMMARY, PORT_MONTH = "gld_borders.dim_port", "gld_borders.fct_port", "gld_borders.fct_port_month"
BORDER_MONTH, BORDER_YEAR = "gld_borders.fct_border_month", "gld_borders.fct_border_year"
FEW = 0.8  # share of the ports of the last 12 months that the newest month should have
SOURCE = "https://data.bts.gov/Research-and-Statistics/Border-Crossing-Entry-Data/keg4-3bc2"
CREDIT = (
    "Source: US Department of Transportation, Bureau of Transportation Statistics, Border Crossing Entry Data, counted "
    "by US Customs and Border Protection, public domain. Only those who enter by land are counted, not those who leave"
)

Column = tuple[str, Any, str]
_TEXT, _INT, _LONG, _NUM, _YES = StringType(), IntegerType(), LongType(), DoubleType(), BooleanType()
_DAY = DateType()
_META: list[Column] = [
    ("_batch_id", _TEXT, "Pipeline run that loaded it"),
    ("_ingested_at", TimestamptzType(), "When it was loaded (UTC)"),
]


def _schema(columns: list[Column], key: int = 0) -> Schema:
    """The first ``key`` columns are required and identify a row."""
    return Schema(
        *[NestedField(i, name, kind, required=i <= key, doc=doc) for i, (name, kind, doc) in enumerate(columns, 1)],
        identifier_field_ids=list(range(1, key + 1)),
    )


def _t(ident: str) -> str:
    return f"lakehouse.{ident}"


RAW_SCHEMA = _schema(
    [
        ("port_name", _TEXT, "Name of the port of entry"),
        ("state", _TEXT, "State"),
        ("port_code", _TEXT, "Code of the port at US Customs and Border Protection"),
        ("border", _TEXT, "US-Mexico Border or US-Canada Border"),
        ("date", _TEXT, "First day of the month"),
        ("measure", _TEXT, "What is counted"),
        ("value", _TEXT, "Count"),
        ("latitude", _TEXT, "Latitude"),
        ("longitude", _TEXT, "Longitude"),
        ("version", _TEXT, "When the source changed the table. It is read again when this changes"),
        *_META,
    ]
)
SILVER_SCHEMA = _schema(
    [
        ("port_code", _TEXT, "Port of entry"),
        ("month", _DAY, "First day of the month"),
        ("measure", _TEXT, "What is counted, as the source calls it"),
        ("port_name", _TEXT, "Name of the port"),
        ("state", _TEXT, "State"),
        ("border", _TEXT, "US-Mexico Border or US-Canada Border"),
        ("crossings", _LONG, "How many entered the USA in the month"),
        ("latitude", _NUM, "Latitude"),
        ("longitude", _NUM, "Longitude"),
        *_META,
    ],
    key=3,
)
_CODE: Column = ("port_code", _TEXT, "Port of entry. Joins to dim_port")
_PORT: Column = ("port", _TEXT, "Border crossing with its state, such as San Ysidro, California")
_STATE: Column = ("state_code", _TEXT, "State such as TX. Joins to dim_state")
_COUNTRY: Column = ("country_code", _TEXT, "Country they come from: MEX or CAN. Joins to dim_country")
_NAME: Column = ("country", _TEXT, "Country on the other side: Mexico or Canada")
_MONTH: Column = ("month", _DAY, "First day of the month")
_YEAR: Column = ("year", _INT, "Year")
_ALL: Column = (
    "people",
    _LONG,
    "People who entered the USA by land: in cars, buses and trains and on foot, not in trucks. Someone who crosses "
    "each day counts each day",
)
_COUNTS: list[Column] = [_ALL, *((m.column, _LONG, f"{m.about}. Empty: none reported") for m in MEASURES)]
_CHANGE: Column = ("people_change_1y_pct", _NUM, "People compared with the same month a year before, %")
_TRUCKS: Column = ("trucks_change_1y_pct", _NUM, "Trucks compared with the same month a year before, %")
# Table: columns, how many are the key, comment, contract
GOLD: dict[str, tuple[Schema, str, Any]] = {
    ident: (_schema(columns, key), f"{comment}. {CREDIT}", contract)
    for ident, columns, key, comment, contract in (
        (
            PORT,
            [
                ("port_code", _TEXT, "Code at US Customs and Border Protection, such as 2504"),
                _PORT,
                ("port_name", _TEXT, "Name without the state. There are two Eastports"),
                _STATE,
                ("state", _TEXT, "State"),
                _COUNTRY,
                _NAME,
                ("latitude", _NUM, "Latitude"),
                ("longitude", _NUM, "Longitude"),
                ("first_month", _DAY, "First month with someone who entered, since 1996"),
                ("last_month", _DAY, "Last month with someone who entered"),
                ("is_open", _YES, "Someone entered in the last 12 months"),
            ],
            1,
            "Border crossings (ports of entry) by land from Mexico and Canada into the USA with their place on the map",
            rules.PORT,
        ),
        (
            SUMMARY,
            [
                _CODE,
                _PORT,
                _STATE,
                ("state", _TEXT, "State"),
                _COUNTRY,
                _NAME,
                ("until_month", _DAY, "Last of the 12 months that are counted, by its first day"),
                *((n, k, f"{d}. Sum of 12 months") for n, k, d in _COUNTS),
                ("people_change_1y_pct", _NUM, "People compared with the 12 months before, %"),
                ("trucks_change_1y_pct", _NUM, "Trucks compared with the 12 months before, %"),
                ("share_of_border_pct", _NUM, "% of the people at the whole border with this country"),
                ("share_of_border_trucks_pct", _NUM, "% of the trucks at the whole border with this country"),
                ("rank_people", _INT, "Rank by people among all ports, 1: the busiest"),
                ("rank_trucks", _INT, "Rank by trucks among all ports, 1: the most"),
                ("busiest_year", _INT, "Year with the most people since 1996"),
                ("people_in_busiest_year", _LONG, "People in that year"),
                ("latitude", _NUM, "Latitude"),
                ("longitude", _NUM, "Longitude"),
            ],
            1,
            "Each border crossing into the USA in the last 12 months: people, cars, trucks, change and rank. For the "
            "busiest border crossings, start here",
            rules.SUMMARY,
        ),
        (
            PORT_MONTH,
            [_CODE, _MONTH, _YEAR, _PORT, _STATE, _COUNTRY, _NAME, *_COUNTS, _CHANGE, _TRUCKS],
            2,
            "People, cars, trucks, buses and trains that entered the USA at each border crossing by month since 1996",
            rules.PORT_MONTH,
        ),
        (
            BORDER_MONTH,
            [
                _COUNTRY,
                _MONTH,
                _YEAR,
                _NAME,
                *_COUNTS,
                ("ports", _INT, "Border crossings where someone entered"),
                _CHANGE,
                _TRUCKS,
                ("is_newest", _YES, "The newest month"),
            ],
            2,
            "People, cars, trucks, buses and trains that entered the USA by land from Mexico and from Canada, by month "
            "since 1996. Add the two countries up for all",
            rules.BORDER_MONTH,
        ),
        (
            BORDER_YEAR,
            [
                _COUNTRY,
                _YEAR,
                _NAME,
                ("months", _INT, "Months in the year that there are figures for"),
                ("is_complete", _YES, "All 12 months. The newest year is mostly not complete"),
                *_COUNTS,
                ("people_change_1y_pct", _NUM, "People compared with the same months of the year before, %"),
                ("trucks_change_1y_pct", _NUM, "Trucks compared with the same months of the year before, %"),
                ("people_vs_2019_pct", _NUM, "People compared with the same months of 2019, before the pandemic, %"),
                ("trucks_vs_2019_pct", _NUM, "Trucks compared with the same months of 2019, %"),
            ],
            2,
            "People, cars, trucks, buses and trains that entered the USA by land from Mexico and from Canada, by year "
            "since 1996, compared with the year before and with 2019",
            rules.BORDER_YEAR,
        ),
    )
}


# ---------------------------------------------------------------------------------------------- steps
def _stamped(rows: pa.Table, run: str) -> pa.Table:
    now = pa.scalar(dt.datetime.now(dt.UTC), pa.timestamp("us", tz="UTC"))
    for name, value in (("_batch_id", run), ("_ingested_at", now)):
        rows = rows.append_column(name, pa.repeat(value, rows.num_rows))
    return rows


def ingest(ctx: StepContext, transport: Any = None, wait_s: float = 1.0) -> StepOutcome:
    ensure_namespace(ctx.catalog, "brz_borders", {"comment": f"Bronze: border crossings, as delivered. {CREDIT}"})
    comment = f"Each count by port and month, as delivered. {CREDIT}"
    tbl = ensure_table(ctx.catalog, RAW, RAW_SCHEMA, properties={"comment": comment})
    known = [r["version"] for r in ctx.sql(f"SELECT DISTINCT version FROM {_t(RAW)}").to_pylist()]  # noqa: S608
    with client(transport) as http:
        loaded = source.load(http, get_settings().borders_url, known[0] if len(known) == 1 else None, wait_s)
    ctx.lineage([SOURCE], [RAW])
    if loaded is None:
        return StepOutcome(rows_in=0, rows_out=0, message="The newest counts are here already")
    rows = loaded.rows
    marked = rows.append_column("version", pa.repeat(loaded.version, rows.num_rows))
    tbl.overwrite(conform(_stamped(marked, ctx.run_id), tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    return StepOutcome(rows_in=rows.num_rows, rows_out=rows.num_rows, message=f"{rows.num_rows:,} counts")


def _read(ctx: StepContext) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.register("raw", ctx.sql(f"SELECT * EXCLUDE (_batch_id, _ingested_at) FROM {_t(RAW)}"))  # noqa: S608
    con.register("states", pa.table({"state": list(STATES), "state_code": list(STATES.values())}))
    con.register("state_of_port", pa.table({"port_code": list(STATE_OF_PORT), "state": list(STATE_OF_PORT.values())}))
    codes, countries = zip(*BORDERS.values(), strict=True)
    con.register("borders", pa.table({"border": list(BORDERS), "country_code": codes, "country": countries}))
    con.execute(f"CREATE TABLE typed AS {sql.TYPED_SQL}")
    return con


def _others(con: duckdb.DuckDBPyConnection, column: str, known: Iterable[str]) -> str:
    """Values that are not among the known ones."""
    found = con.sql(f"SELECT DISTINCT {column} FROM typed WHERE {column} IS NOT NULL").fetchall()  # noqa: S608
    return ", ".join(sorted({v for (v,) in found} - set(known)))


def refine(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "slv_borders", {"comment": f"Silver: border crossings, typed. {CREDIT}"})
    comment = f"Each count by port, month and measure. {CREDIT}"
    tbl = ensure_table(ctx.catalog, SILVER, SILVER_SCHEMA, properties={"comment": comment})
    con = _read(ctx)
    ((unread, double, gaps, no_state, few),) = con.sql(
        "WITH m AS (SELECT month, count(DISTINCT port_code) AS ports FROM typed WHERE crossings > 0 GROUP BY 1) SELECT "
        "(SELECT count(*) FROM raw WHERE value IS NOT NULL AND (try_cast(value AS BIGINT) IS NULL "
        "OR try_cast(value AS BIGINT) < 0)), "
        "(SELECT count(*) - count(DISTINCT (port_code, month, measure)) FROM typed), "
        "(SELECT date_diff('month', min(month), max(month)) + 1 - count(DISTINCT month) FROM typed), "
        "(SELECT count(DISTINCT port_code) FROM typed WHERE state IS NULL), "
        "(SELECT arg_max(ports, month) / max(ports) FILTER (month > (SELECT max(month) FROM m) - INTERVAL 12 MONTH) "
        "FROM m)"
    ).fetchall()
    unknown = "; ".join(
        x
        for x in (
            _others(con, "measure", [m.source for m in MEASURES]),
            _others(con, "border", BORDERS),
            _others(con, "state", STATES),
        )
        if x
    )
    checks = [
        ctx.quality(SILVER, "every count is a number", unread == 0, unread, 0),
        ctx.quality(SILVER, "each port, month and measure is there once", double == 0, double, 0),
        ctx.quality(SILVER, "no month is missing", gaps == 0, gaps, 0),
        ctx.quality(SILVER, "measures, borders and states are the known ones", not unknown, unknown or 0, 0),
    ]
    ctx.quality(SILVER, "every port has a state", no_state == 0, no_state, 0, warn_only=True)
    ctx.quality(SILVER, "the newest month has most ports", few >= FEW, round(few, 2), FEW, warn_only=True)
    if not all(checks):
        raise DataQualityError(
            f"{unread} counts are no numbers, {double} are there twice, {gaps} months are missing, and names that "
            f"are not known: {unknown or 'none'}"
        )
    rows = con.sql("SELECT * FROM typed WHERE crossings IS NOT NULL ORDER BY ALL").to_arrow_table()
    tbl.overwrite(conform(_stamped(rows, ctx.run_id), tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([RAW], [SILVER])
    return StepOutcome(rows_in=rows.num_rows, rows_out=rows.num_rows, message=f"{rows.num_rows:,} counts")


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_borders", {"comment": f"Gold: who enters the USA by land. {CREDIT}"})
    con = _read(ctx)
    con.execute(sql.PORT_SQL)
    queries = {
        PORT: "SELECT * FROM ports ORDER BY port_code",
        SUMMARY: sql.SUMMARY_SQL,
        PORT_MONTH: sql.PORT_MONTH_SQL,
        BORDER_MONTH: sql.BORDER_MONTH_SQL,
        BORDER_YEAR: sql.BORDER_YEAR_SQL,
    }
    ready = {ident: con.sql(query).to_arrow_table() for ident, query in queries.items()}
    # Everything is checked before the first table changes.
    for ident, data in ready.items():
        validate(ctx, ident, GOLD[ident][2], data)
    for ident, data in ready.items():
        schema, comment, _ = GOLD[ident]
        tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": comment})
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([RAW], list(GOLD))
    con.register("newest", ready[BORDER_YEAR])
    told = con.sql(
        "SELECT country, people / 1e6, people_change_1y_pct, months, year FROM newest "
        "WHERE year = (SELECT max(year) FROM newest) ORDER BY people DESC"
    ).fetchall()
    n = sum(data.num_rows for data in ready.values())
    return StepOutcome(
        rows_in=n,
        rows_out=n,
        snapshot_id=ctx.catalog.load_table(PORT_MONTH).current_snapshot().snapshot_id,
        message=f"{told[0][3]} months of {told[0][4]}: "
        + ", ".join(
            f"{people:.1f} million entries from {country}" + (f" ({change:+.1f}%)" if change is not None else "")
            for country, people, change, _, _ in told
        ),
    )


pipeline = Pipeline(
    name="borders_medallion",
    title="Who enters the USA by land: Bronze → Silver → Gold",
    description="Loads the border crossings of the Bureau of Transportation Statistics: people, pedestrians, cars, "
    "trucks, buses and trains that enter the USA from Mexico and Canada at each port of entry in each month since "
    "1996. Builds a dimension of border crossings with their place on the map, one row for each crossing now, and "
    "tables by month and year for both borders in Gold.",
    domain="borders",
    example="Which are the busiest border crossings from Mexico into the USA?",
    refresh=Refresh("25 9 * * 3"),
    joins=(
        *(Join(t, PORT, "port_code") for t in (SUMMARY, PORT_MONTH)),
        *(
            Join(t, "gld_countries.dim_country", "country_code")
            for t in (PORT, SUMMARY, PORT_MONTH, BORDER_MONTH, BORDER_YEAR)
        ),
        *(Join(t, "gld_us_banks.dim_state", "state_code") for t in (PORT, SUMMARY, PORT_MONTH)),
    ),
    topics=(
        "border crossing",
        "border crossings",
        "cross the border",
        "crossed the border",
        "crossing the border",
        "ports of entry",
        "port of entry",
        "mexican border",
        "canadian border",
        "border with mexico",
        "border with canada",
        "land border",
        "trucks from mexico",
        "trucks from canada",
        "people from canada",
        "visitors from canada",
        "canadians",
        "pedestrians from mexico",
        "san ysidro",
        "tijuana",
        "laredo",
    ),
    steps=[
        Step("ingest", "Download the counts if they changed", ingest, [SOURCE], [RAW]),
        Step("refine", "Type and check them", refine, [RAW], [SILVER]),
        Step("gold", "Ports, months, years and changes", build_gold, [RAW], list(GOLD)),
    ],
)
