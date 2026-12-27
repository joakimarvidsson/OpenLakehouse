"""New homes: building permits of each county and state of the USA in each year, and of the months so far → Bronze →
Silver → Gold (ADR-0211).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_homes.permits_raw``         lines of the files as delivered, as text, one partition for each file
* ``slv_homes.permits``             typed, one row for each place and year; do not add up areas
* ``gld_homes.fct_county_year``, ``fct_state_year``, ``fct_usa_year``                   whole years
* ``gld_homes.fct_county_this_year``, ``fct_state_this_year``, ``fct_usa_this_year``    the months so far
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
    Param,
    Pipeline,
    Refresh,
    Step,
    StepContext,
    StepOutcome,
)
from openlakehouse.pipelines.us_states import STATES
from openlakehouse.quality import validate
from pyiceberg.expressions import In
from pyiceberg.schema import Schema
from pyiceberg.types import DateType, DoubleType, IntegerType, LongType, NestedField, StringType, TimestamptzType

from . import rules, source
from . import transforms as sql

RAW, PERMITS = "brz_homes.permits_raw", "slv_homes.permits"
AREAS = ("county", "state", "usa")
COUNTY_YEAR, STATE_YEAR, USA_YEAR = (f"gld_homes.fct_{area}_year" for area in AREAS)
COUNTY_NOW, STATE_NOW, USA_NOW = (f"gld_homes.fct_{area}_this_year" for area in AREAS)
SOURCE = "https://www.census.gov/construction/bps/"
CREDIT = "Source: US Census Bureau, Building Permits Survey"
STATES_FIT, COUNTIES_FIT = 0.0001, 0.05  # shares by which the sum of the places may differ from the country
SAME_COUNTIES_SINCE = 2004  # from then on the files of counties and states have the same numbers

Column = tuple[str, Any, str]
_TEXT, _INT, _BIG, _NUM = StringType(), IntegerType(), LongType(), DoubleType()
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
        ("file", _TEXT, "Name of the file"),
        ("version", _TEXT, "Name of the file, and when the Bureau wrote it"),
        ("area", _TEXT, "county or state. The files of states have regions and the country as well"),
        ("year", _INT, "Year"),
        ("so_far", _INT, "Last month of the months so far, or 0 for the whole year"),
        *((name, _TEXT, "As delivered. told_: without estimates") for name in source.ALL_COLUMNS),
        *_META,
    ]
)
_FIGURES: list[Column] = [
    ("homes", _BIG, "New homes that got a permit: houses and apartments. Most are started soon after"),
    ("single_homes", _BIG, "Those in houses for one family"),
    ("homes_2_to_4", _BIG, "Those in buildings with two to four homes"),
    ("apartments", _BIG, "Those in buildings with five homes or more"),
]
_APARTMENTS_PCT: Column = ("apartments_pct", _NUM, "Share of the homes in buildings with five or more, %")
_BUILDINGS: Column = ("buildings", _BIG, "Buildings with these homes")
_VALUE: Column = ("value_usd", _BIG, "Cost of building them as told for the permit, US dollars. Without the land")
_ALL_FIGURES: list[Column] = [
    *_FIGURES,
    _APARTMENTS_PCT,
    _BUILDINGS,
    _VALUE,
    ("value_per_home_usd", _NUM, "value_usd for each home. Not a price: without land and profit"),
    ("estimated_pct", _NUM, "Share of the homes that the Bureau estimated, because an office did not answer, %"),
]
SILVER_SCHEMA = _schema(
    [
        ("area", _TEXT, "county, rest of a state, state, territory, division, region or usa. Do not add them up"),
        ("place", _TEXT, "Number of the county (five digits) or state (two), R1 to R4, D1 to D9, or US"),
        ("year", _INT, "Year"),
        ("so_far", _INT, "Last month of the months so far, or 0 for the whole year"),
        ("name", _TEXT, "Name in that year"),
        ("state_number", _TEXT, "Number of the state (FIPS)"),
        *_FIGURES,
        _BUILDINGS,
        _VALUE,
        ("homes_told", _BIG, "Homes without the estimates for offices that did not answer"),
        *_META,
    ],
    key=4,
)
_STATE: Column = ("state_code", _TEXT, "State such as TX, or DC. Joins to dim_state")
_KEYS: dict[str, tuple[list[Column], list[Column], str]] = {  # key, names, words
    "county": (
        [("county_code", _TEXT, "Number of the county (FIPS), five digits. Joins to dim_county")],
        [("county", _TEXT, "County and state, such as Cook, Illinois"), _STATE],
        "each US county. A county without a row has no office that gives permits. It can have new homes",
    ),
    "state": ([_STATE], [], "each US state"),
    "usa": ([], [], "the USA"),
}
# Table: columns, comment, contract, query
GOLD: dict[str, tuple[Schema, str, Any, str]] = {}
for _area, (_key, _names, _words) in _KEYS.items():
    _since = 1990 if _area == "county" else 1980
    GOLD[f"gld_homes.fct_{_area}_year"] = (
        _schema(
            [
                *_key,
                ("year", _INT, "Year"),
                *_names,
                *_ALL_FIGURES,
                (
                    "homes_change_pct",
                    _NUM,
                    "homes against the year before, %. "
                    "Large where few homes were built: for the most homes order by homes",
                ),
            ],
            len(_key) + 1,
        ),
        f"New homes by building permits in each whole year since {_since}, for {_words}. {CREDIT}",
        rules.by_year(_area),
        sql.by_year(_area),
    )
    GOLD[f"gld_homes.fct_{_area}_this_year"] = (
        _schema(
            [
                *_key,
                ("month_end", DateType(), "End of the last month that is in"),
                *_names,
                *_ALL_FIGURES,
                ("homes_year_before", _BIG, "homes in the same months of the year before"),
                (
                    "homes_change_pct",
                    _NUM,
                    "homes against the same months of the year before, %. "
                    "Large where few homes were built: for the most homes order by homes",
                ),
            ],
            len(_key) + 1,
        ),
        f"New homes by building permits this year so far, from January to month_end, for {_words}. {CREDIT}",
        rules.so_far(_area),
        sql.so_far(_area),
    )


# ---------------------------------------------------------------------------------------------- helpers
def first_year(params: dict[str, Any], today: dt.date | None = None) -> int:
    first = int(params.get("first_year") or source.FIRST_YEAR)
    last = (today or dt.datetime.now(dt.UTC).date()).year - 2  # a year is told in the spring after it
    if not source.FIRST_YEAR <= first <= last:
        raise ValueError(f"first_year must be a year from {source.FIRST_YEAR} to {last}")
    return first


def _stamped(ctx: StepContext, rows: pa.Table, **values: Any) -> pa.Table:
    now = pa.scalar(dt.datetime.now(dt.UTC), pa.timestamp("us", tz="UTC"))
    for name, value in (values | {"_batch_id": ctx.run_id, "_ingested_at": now}).items():
        rows = rows.append_column(name, pa.repeat(value, rows.num_rows))
    return rows


def _connect() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    states = [{"state_code": c, "name": name, "state": name.upper()} for c, (name, _, _) in STATES.items()]
    con.register("states", pa.Table.from_pylist(states))
    return con


# ---------------------------------------------------------------------------------------------- steps
def ingest(ctx: StepContext, transport: Any = None, wait_s: float = 1.0) -> StepOutcome:
    first = first_year(ctx.params)
    ensure_namespace(ctx.catalog, "brz_homes", {"comment": f"Bronze: building permits as delivered. {CREDIT}"})
    tbl = ensure_table(ctx.catalog, RAW, RAW_SCHEMA, properties={"comment": f"As delivered. {CREDIT}"})
    known = {
        r["version"]
        for r in ctx.sql(f"SELECT DISTINCT version FROM {_t(RAW)}").to_pylist()  # noqa: S608
    }
    held = {
        r["file"]
        for r in ctx.sql(f"SELECT DISTINCT file FROM {_t(RAW)} WHERE so_far > 0").to_pylist()  # noqa: S608
    }
    url, parts, gone = get_settings().homes_url.rstrip("/"), [], []
    with source.client(transport) as http:
        files = source.files(http, url, first, wait_s)
        for file in files:
            held.discard(file.path)
            if file.version in known:
                continue
            rows = source.load(http, url, file, wait_s)
            year, so_far = pa.scalar(file.year, pa.int32()), pa.scalar(file.so_far, pa.int32())
            of_file = {"file": file.path, "version": file.version, "area": file.area, "year": year, "so_far": so_far}
            parts.append(conform(_stamped(ctx, rows, **of_file), tbl))
            gone.append(file.path)
    if parts:
        # One commit: the months so far take the place of those of the month before.
        tbl.overwrite(
            pa.concat_tables(parts),
            overwrite_filter=In("file", [*gone, *held]),
            snapshot_properties={"olh.run_id": ctx.run_id},
        )
    n = sum(p.num_rows for p in parts)
    ctx.lineage([SOURCE], [RAW])
    return StepOutcome(rows_in=n, rows_out=n, message=f"{len(parts)} files, {n} rows" if n else "no file has changed")


def refine(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "slv_homes", {"comment": f"Silver: checked building permits. {CREDIT}"})
    tbl = ensure_table(
        ctx.catalog, PERMITS, SILVER_SCHEMA, properties={"comment": f"Building permits by place, typed. {CREDIT}"}
    )
    con = _connect()
    con.register("raw", ctx.sql(f"SELECT * FROM {_t(RAW)}"))  # noqa: S608
    twice = [t for (t,) in con.sql(sql.TWICE_SQL).fetchall()]
    con.execute(f"CREATE TABLE numbers AS {sql.NUMBERS_SQL.format(column='state', table='raw')}")
    con.execute(f"CREATE TABLE permits AS {sql.SILVER_SQL}")
    apart = []
    for year, so_far, counties, states, usa in con.sql(sql.FIT_SQL).fetchall():
        allowed = STATES_FIT if year >= SAME_COUNTIES_SINCE and not so_far else COUNTIES_FIT
        if (
            usa is None
            or abs((states or 0) - usa) > STATES_FIT * usa
            or (counties and abs(counties - usa) > allowed * usa)
        ):
            apart.append(f"{year}: {counties} in counties, {states} in states, {usa} in the country")
    checks = [
        ctx.quality(PERMITS, "a county has one row for each year", not twice, twice[:10], "none"),
        ctx.quality(PERMITS, "counties and states add up to the country", not apart, apart[:10], "none"),
    ]
    if not all(checks):
        raise DataQualityError(f"The permits do not fit together: {'; '.join([*twice, *apart][:10])}")
    rows = _stamped(ctx, con.sql("SELECT * FROM permits ORDER BY area, place, year, so_far").to_arrow_table())
    tbl.overwrite(conform(rows, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([RAW], [PERMITS])
    return StepOutcome(rows_in=rows.num_rows, rows_out=rows.num_rows, message=f"{rows.num_rows} rows")


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_homes", {"comment": f"Gold: new homes in the USA. {CREDIT}"})
    con = _connect()
    con.register("permits", ctx.sql(f"SELECT * FROM {_t(PERMITS)}"))  # noqa: S608
    con.execute(f"CREATE TABLE numbers AS {sql.NUMBERS_SQL.format(column='state_number', table='permits')}")
    con.execute(f"CREATE TABLE places AS {sql.PLACES_SQL}")
    ready = {ident: con.sql(query).to_arrow_table() for ident, (_, _, _, query) in GOLD.items()}
    # Everything is checked before the first table changes.
    for ident, data in ready.items():
        validate(ctx, ident, GOLD[ident][2], data)
    for ident, data in ready.items():
        schema, comment, _, _ = GOLD[ident]
        tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": comment})
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([PERMITS], list(GOLD))
    (now,) = ready[USA_NOW].to_pylist()
    counties = len(set(ready[COUNTY_YEAR]["county_code"].to_pylist()))
    return StepOutcome(
        rows_in=ready[COUNTY_YEAR].num_rows,
        rows_out=sum(data.num_rows for data in ready.values()),
        snapshot_id=ctx.catalog.load_table(COUNTY_YEAR).current_snapshot().snapshot_id,
        message=f"{counties} counties, {now['homes']:,} new homes in the USA this year until {now['month_end']}",
    )


_COUNTY_DIM, _STATE_DIM = "gld_us_counties.dim_county", "gld_us_banks.dim_state"
pipeline = Pipeline(
    name="homes_medallion",
    title="New homes in the USA: Bronze → Silver → Gold",
    description="Loads how many new homes got a building permit in each of 3,000 counties of the USA since 1990 and in "
    "each state since 1980, and this year so far, from the Building Permits Survey of the US Census Bureau. Tells "
    "houses from apartments, what they cost to build and the change against the year before in Gold.",
    domain="homes",
    example="Which counties got the most new homes this year?",
    refresh=Refresh("20 9 * * 5"),
    headlines=(
        Headline("New homes in the USA this year, against the year before", USA_NOW, "homes_change_pct", "month_end"),
    ),
    joins=(
        *(Join(fact, _COUNTY_DIM, "county_code") for fact in (COUNTY_YEAR, COUNTY_NOW)),
        *(Join(fact, _STATE_DIM, "state_code") for fact in (STATE_YEAR, STATE_NOW)),
    ),
    topics=(
        "new homes",
        "new houses",
        "apartments",
        "homes built",
        "houses built",
        "building permit",
        "housing permit",
        "homes are built",
        "build the most",
        "home construction",
        "housing construction",
        "housing starts",
        "housing supply",
    ),
    params=[
        Param(
            "first_year",
            "integer",
            source.FIRST_YEAR,
            "First year to load, 1980 or later. Files that did not change are not loaded again",
        )
    ],
    validate=lambda p: (first_year(p), None)[1],
    steps=[
        Step("ingest", "Download the files that changed", ingest, [SOURCE], [RAW]),
        Step("refine", "Give types, and compare counties and states with the country", refine, [RAW], [PERMITS]),
        Step("build_gold", "Add names, shares and changes", build_gold, [PERMITS], list(GOLD)),
    ],
)
