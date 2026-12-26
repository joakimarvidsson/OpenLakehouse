"""Electricity medallion pipeline: what every country makes its electricity from, from Ember → Bronze → Silver → Gold
(ADR-0135).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_electricity.generation_raw``  both files as delivered, as text, one set for each edition of a file
* ``slv_electricity.observations``    one checked value for each country, period and source, with Ember's totals
* ``slv_electricity.areas``           countries and groups, as the newest rows describe them
* ``slv_electricity.rejects``         rows that were set aside, with the reason
* ``gld_electricity.dim_country``     location dimension: name, continent, region, groups it belongs to
* ``gld_electricity.dim_source``      solar, wind, coal and so on: group, clean or not
* ``gld_electricity.fct_source_year`` and ``fct_source_month``   one row for each country, source and period
* ``gld_electricity.fct_country_year`` and ``fct_country_month`` one row for each country and period: use, shares, CO2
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
from .rules import SILVER_CONTRACT, source_contract
from .sources import DEMAND, GROUP_CODES, IMPORTS, SOURCES, SUMS, TOTAL
from .transforms import (
    AREAS_SQL,
    DIM_COUNTRY_SQL,
    DIM_SOURCE_SQL,
    SILVER_SQL,
    TOTALS_SQL,
    country_sql,
    source_sql,
)

BRONZE = "brz_electricity.generation_raw"
SILVER = "slv_electricity.observations"
AREAS = "slv_electricity.areas"
REJECTS = "slv_electricity.rejects"
DIM_COUNTRY = "gld_electricity.dim_country"
DIM_SOURCE = "gld_electricity.dim_source"
SOURCE_YEAR = "gld_electricity.fct_source_year"
SOURCE_MONTH = "gld_electricity.fct_source_month"
COUNTRY_YEAR = "gld_electricity.fct_country_year"
COUNTRY_MONTH = "gld_electricity.fct_country_month"
SOURCE = "https://ember-energy.org/data/yearly-electricity-data/"
CREDIT = "Source: Ember, ember-energy.org, CC BY 4.0"
# The licence asks to say so where the data was changed.
CHANGED = f"{CREDIT}. Shares, changes and sums are calculated here"

Column = tuple[str, Any, str]
_META: list[Column] = [
    ("_batch_id", StringType(), "Pipeline run that loaded it"),
    ("_ingested_at", TimestamptzType(), "When it was loaded (UTC)"),
]
_CODE: Column = (
    "country_code",
    StringType(),
    "ISO code of three letters, such as SWE, or the code of a group, such as WLD for the world. Joins to dim_country",
)
_KEY: Column = ("source_key", StringType(), "What it is made from, such as solar: joins to dim_source")
_YEAR: Column = ("year", LongType(), "Calendar year")
_MONTH: Column = ("month", DateType(), "First day of the month")
_TWH: Column = ("generation_twh", DoubleType(), "Electricity that was made, in TWh (billion kWh)")
_CO2: Column = ("emissions_mt", DoubleType(), "Greenhouse gases over the whole life of the plants, million tonnes CO2e")


def _schema(columns: list[Column], key: int = 0) -> Schema:
    """The first ``key`` columns are required and identify a row."""
    return Schema(
        *[NestedField(i, name, kind, required=i <= key, doc=doc) for i, (name, kind, doc) in enumerate(columns, 1)],
        identifier_field_ids=list(range(1, key + 1)),
    )


BRONZE_SCHEMA = _schema(
    [
        *((c, StringType(), "As delivered") for c in source.VALUE_COLUMNS),
        ("edition", StringType(), "Digest of the file"),
        *_META,
    ]
)
SILVER_SCHEMA = _schema(
    [
        ("frequency", StringType(), "year or month: never add the two up"),
        _CODE,
        ("period_start", DateType(), "First day of the year or month"),
        ("item", StringType(), f"A source of dim_source, or one of Ember's totals: {TOTAL}, {DEMAND}, {IMPORTS}"),
        ("generation_twh", DoubleType(), "TWh"),
        ("capacity_gw", DoubleType(), "What the plants can deliver at once, GW. Only for years"),
        _CO2,
        *_META,
    ],
    key=4,
)
_ABOUT: list[Column] = [
    _CODE,
    ("country_name", StringType(), "Name in English"),
    ("is_group", BooleanType(), "Several countries, such as World or EU. Leave groups out of a sum"),
    ("continent", StringType(), "Empty for groups"),
    ("ember_region", StringType(), "Ember's part of the world, which has the Middle East apart. Empty for groups"),
    ("is_eu_member", BooleanType(), "Member of the European Union"),
    ("is_oecd_member", BooleanType(), "Member of the OECD"),
    ("is_g20_member", BooleanType(), "Member of the G20"),
]
AREAS_SCHEMA = _schema([*_ABOUT, *_META], key=1)
REJECTS_SCHEMA = _schema(
    [
        ("frequency", StringType(), "year or month"),
        ("area", StringType(), "Country as delivered"),
        ("period", StringType(), "Period as delivered"),
        ("source", StringType(), "Source as delivered"),
        ("value", StringType(), "TWh as delivered"),
        ("reason", StringType(), "Why it was set aside"),
        *_META,
    ]
)


def _facts(period: Column) -> tuple[Schema, Schema]:
    """The schemas of the facts by source and by country, for years or months."""
    before = "the year before" if period is _YEAR else "the same month of the year before"
    capacity: list[Column] = [("capacity_gw", DoubleType(), "What the plants can deliver at once, GW")]
    return (
        _schema(
            [
                _CODE,
                _KEY,
                period,
                _TWH,
                ("share_pct", DoubleType(), "Share of all electricity that the country made, in %"),
                ("change_1y_twh", DoubleType(), f"Change since {before}, TWh"),
                *(capacity if period is _YEAR else []),
                _CO2,
            ],
            key=3,
        ),
        _schema(
            [
                _CODE,
                period,
                _TWH,
                ("demand_twh", DoubleType(), "Electricity that was used: made and net imports, TWh"),
                ("net_imports_twh", DoubleType(), "Bought from other countries, TWh. Negative: sold more than bought"),
                *((f"{s.source_key}_twh", DoubleType(), f"Made from: {s.source_name}, TWh") for s in SOURCES),
                _CO2,
                ("clean_pct", DoubleType(), "Share of renewable and nuclear electricity in what was made, %"),
                ("renewable_pct", DoubleType(), "Share of sun, wind, water, biomass and other renewables, %"),
                ("solar_wind_pct", DoubleType(), "Share of sun and wind, %"),
                ("fossil_pct", DoubleType(), "Share of coal, gas and other fossil fuels, %"),
                ("co2_g_per_kwh", DoubleType(), "Greenhouse gases for each kWh that was made, grams CO2e"),
                ("demand_change_1y_pct", DoubleType(), f"Change of demand_twh since {before}, %"),
            ],
            key=2,
        ),
    )


_BY_YEAR, _BY_MONTH = _facts(_YEAR), _facts(_MONTH)
_JOIN = "Join dim_country on country_code, and leave out rows with is_group in a sum"
GOLD: dict[str, tuple[Schema, str]] = {
    DIM_COUNTRY: (
        _schema(
            [
                *_ABOUT,
                ("first_year", LongType(), "First year with a value"),
                ("last_year", LongType(), "Last year with a value"),
                ("first_month", DateType(), "First month with a value. Empty: only years"),
                ("last_month", DateType(), "Last month with a value"),
            ],
            key=1,
        ),
        f"Countries and groups of countries with their electricity. Join on country_code. {CREDIT}",
    ),
    DIM_SOURCE: (
        _schema(
            [
                ("source_key", StringType(), "The key the facts join to, such as solar"),
                ("source_name", StringType(), "Name"),
                ("source_group", StringType(), "Renewable, Nuclear or Fossil"),
                ("is_clean", BooleanType(), "Renewable or nuclear"),
                ("is_renewable", BooleanType(), "Sun, wind, water, biomass and other renewables"),
                ("sort_order", LongType(), "Order for a chart"),
            ],
            key=1,
        ),
        f"What electricity is made from. {CREDIT}",
    ),
    SOURCE_YEAR: (_BY_YEAR[0], f"Electricity by country, source and year. {_JOIN}. {CHANGED}"),
    SOURCE_MONTH: (
        _BY_MONTH[0],
        f"Electricity by country, source and month, for about 90 countries. {_JOIN}. {CHANGED}",
    ),
    COUNTRY_YEAR: (
        _BY_YEAR[1],
        f"One row for each country and year: electricity made and used, by source, clean share and CO2. {_JOIN}. "
        f"{CHANGED}",
    ),
    COUNTRY_MONTH: (
        _BY_MONTH[1],
        f"One row for each country and month, for about 90 countries: electricity made and used, by source, clean "
        f"share and CO2. {_JOIN}. {CHANGED}",
    ),
}


def _t(ident: str) -> str:
    return f"lakehouse.{ident}"


# ---------------------------------------------------------------------------------------------- steps
def ingest(ctx: StepContext, transport: Any = None, wait_s: float = 1.0) -> StepOutcome:
    ensure_namespace(ctx.catalog, "brz_electricity", {"comment": f"Bronze: electricity as delivered. {CREDIT}"})
    tbl = ensure_table(ctx.catalog, BRONZE, BRONZE_SCHEMA, properties={"comment": f"As delivered. {CREDIT}"})
    known = {
        r["frequency"]: r["edition"]
        for r in ctx.sql(
            f"SELECT frequency, arg_max(edition, _ingested_at) AS edition FROM {_t(BRONZE)} GROUP BY 1"  # noqa: S608
        ).to_pylist()
    }
    url, new = get_settings().electricity_url.rstrip("/"), {}
    with source.client(transport) as http:
        for frequency in source.FILES:
            digest, rows = source.fetch(http, url, frequency, wait_s)
            if not ctx.quality(BRONZE, f"the file by {frequency} has rows", rows.num_rows > 0, rows.num_rows, "> 0"):
                raise DataQualityError(f"Ember's file by {frequency} has no rows")
            if known.get(frequency) != digest:
                new[frequency] = rows.append_column("edition", pa.repeat(digest, rows.num_rows))
    if not new:
        ctx.log("These editions are loaded already")
        return StepOutcome(rows_in=0, rows_out=0, message="these editions are loaded already")
    data = pa.concat_tables(new.values())
    n, now = data.num_rows, pa.scalar(dt.datetime.now(dt.UTC), pa.timestamp("us", tz="UTC"))
    data = data.append_column("_batch_id", pa.repeat(ctx.run_id, n)).append_column("_ingested_at", pa.repeat(now, n))
    tbl.append(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SOURCE], [BRONZE])
    return StepOutcome(rows_in=n, rows_out=n, message=f"{n} rows, by {' and by '.join(new)}")


def _connect() -> duckdb.DuckDBPyConnection:
    """DuckDB with the sources and the names that we know."""
    con = duckdb.connect()
    sources = [s._asdict() | {"is_clean": s.is_clean, "is_renewable": s.source_group == "Renewable"} for s in SOURCES]
    totals = {"Total generation": TOTAL, "Demand": DEMAND, "Net imports": IMPORTS}
    items = {s.source_name: s.source_key for s in SOURCES} | totals
    con.register("sources", pa.Table.from_pylist(sources))
    con.register("items", pa.table({"name": list(items), "item": list(items.values())}))
    con.register("sums", pa.table({"name": list(SUMS)}))
    con.register("group_codes", pa.table({"area": list(GROUP_CODES), "code": list(GROUP_CODES.values())}))
    return con


def refine(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "slv_electricity", {"comment": f"Silver: checked electricity. {CREDIT}"})
    tbl = ensure_table(ctx.catalog, SILVER, SILVER_SCHEMA, properties={"comment": f"Checked values. {CREDIT}"})
    areas = ensure_table(ctx.catalog, AREAS, AREAS_SCHEMA, properties={"comment": f"Countries and groups. {CREDIT}"})
    rejects = ensure_table(
        ctx.catalog, REJECTS, REJECTS_SCHEMA, properties={"comment": "Rows of the newest editions that were set aside"}
    )
    con = _connect()
    con.register(
        "batch",
        ctx.sql(
            f"SELECT * FROM {_t(BRONZE)} "  # noqa: S608
            "QUALIFY _ingested_at = max(_ingested_at) OVER (PARTITION BY frequency)"
        ),
    )
    con.execute(f"CREATE TABLE sorted AS {SILVER_SQL}")
    good = con.sql(
        "SELECT frequency, country_code, period_start, item, generation_twh, capacity_gw, emissions_mt, _batch_id, "
        "_ingested_at FROM sorted WHERE reason IS NULL ORDER BY 1, 2, 3, 4"
    ).to_arrow_table()
    bad = con.sql(
        "SELECT frequency, area, period, source, raw_value AS value, reason, _batch_id, _ingested_at "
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
        (areas, con.sql(f"{AREAS_SQL} ORDER BY 1").to_arrow_table()),
        (tbl, good),
    ):
        table.overwrite(conform(data, table), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([BRONZE], [SILVER, AREAS, REJECTS])
    return StepOutcome(rows_in=n, rows_out=good.num_rows, message=f"{good.num_rows} values, {bad.num_rows} set aside")


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_electricity", {"comment": f"Gold: electricity of the world. {CREDIT}"})
    con = _connect()
    con.register("observations", ctx.sql(f"SELECT * FROM {_t(SILVER)}"))
    con.register("areas", ctx.sql(f"SELECT * FROM {_t(AREAS)}"))
    built = {
        DIM_COUNTRY: con.sql(f"{DIM_COUNTRY_SQL} ORDER BY country_code").to_arrow_table(),
        DIM_SOURCE: con.sql(f"{DIM_SOURCE_SQL} ORDER BY sort_order").to_arrow_table(),
        SOURCE_YEAR: con.sql(f"{source_sql('year')} ORDER BY 1, 2, 3").to_arrow_table(),
        SOURCE_MONTH: con.sql(f"{source_sql('month')} ORDER BY 1, 2, 3").to_arrow_table(),
        COUNTRY_YEAR: con.sql(f"{country_sql('year')} ORDER BY 1, 2").to_arrow_table(),
        COUNTRY_MONTH: con.sql(f"{country_sql('month')} ORDER BY 1, 2").to_arrow_table(),
    }
    wanted, countries = con.execute(
        "SELECT count(*) FILTER (item IN (SELECT source_key FROM sources)), count(DISTINCT country_code) "
        "FROM observations"
    ).fetchall()[0]
    rows = built[SOURCE_YEAR].num_rows + built[SOURCE_MONTH].num_rows
    compared, parts_off, demand_off = con.execute(TOTALS_SQL).fetchall()[0]
    checks = [
        ctx.quality(SOURCE_YEAR, "one row for each checked value", rows == wanted > 0, rows, wanted),
        ctx.quality(
            DIM_COUNTRY, "every country is there", built[DIM_COUNTRY].num_rows == countries, built[DIM_COUNTRY].num_rows
        ),
        ctx.quality(
            COUNTRY_YEAR,
            "the sources add up to Ember's total",
            parts_off <= 0.01 * compared,
            f"{parts_off} of {compared} differ",
            "at most 1% by more than 0.5%",
        ),
        ctx.quality(
            COUNTRY_YEAR,
            "what was made and imported was used",
            demand_off <= 0.01 * compared,
            f"{demand_off} of {compared} differ",
            "at most 1% by more than 0.5%",
        ),
    ]
    if not all(checks):
        raise DataQualityError("the sources, the totals and the countries do not fit together")
    validate(ctx, SOURCE_YEAR, source_contract("year"), built[SOURCE_YEAR])
    validate(ctx, SOURCE_MONTH, source_contract("month"), built[SOURCE_MONTH])
    # Only after every check: a run that fails leaves Gold as it was. The dimensions go first, so that no fact is
    # without its country in between.
    for ident, data in built.items():
        schema, comment = GOLD[ident]
        tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": comment})
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SILVER, AREAS], list(built))
    return StepOutcome(
        rows_in=wanted,
        rows_out=rows,
        snapshot_id=ctx.catalog.load_table(COUNTRY_YEAR).current_snapshot().snapshot_id,
        message=f"{countries} countries and groups, {rows} rows by source",
    )


pipeline = Pipeline(
    name="electricity_medallion",
    title="Electricity of the world: Bronze → Silver → Gold",
    description="Loads what about 210 countries make their electricity from, by year since 1985 and by month for "
    "about 90 of them, from Ember, and builds a location dimension of countries and facts by source and by country in "
    "Gold: solar, wind, nuclear, coal, imports, clean share and CO2.",
    domain="electricity",
    example="Which countries make the largest share of their electricity from solar?",
    refresh=Refresh("0 8 * * 1,4"),
    headlines=(
        Headline(
            "Clean electricity in the USA",
            "gld_electricity.fct_country_month",
            "clean_pct",
            "month",
            "%",
            "country_code = 'USA'",
        ),
        Headline(
            "Electricity from sun and wind in the USA",
            "gld_electricity.fct_country_month",
            "solar_wind_pct",
            "month",
            "%",
            "country_code = 'USA'",
        ),
    ),
    joins=(
        *(Join(t, DIM_COUNTRY, "country_code") for t in (SOURCE_YEAR, SOURCE_MONTH, COUNTRY_YEAR, COUNTRY_MONTH)),
        *(Join(t, DIM_SOURCE, "source_key") for t in (SOURCE_YEAR, SOURCE_MONTH)),
        Join(DIM_COUNTRY, "gld_countries.dim_country", "country_code"),
    ),
    topics=(
        "electricity",
        "solar power",
        "wind power",
        "nuclear power",
        "coal power",
        "hydropower",
        "renewable energy",
        "clean energy",
        "power generation",
        "power plant",
        "energy mix",
        "carbon intensity",
    ),
    steps=[
        Step("ingest", "Download both files and append new editions", ingest, [SOURCE], [BRONZE]),
        Step("refine", "Check each value, set bad ones aside", refine, [BRONZE], [SILVER, AREAS, REJECTS]),
        Step(
            "build_gold",
            "Build the countries, the sources and the facts",
            build_gold,
            [SILVER, AREAS],
            [DIM_COUNTRY, DIM_SOURCE, SOURCE_YEAR, SOURCE_MONTH, COUNTRY_YEAR, COUNTRY_MONTH],
        ),
    ],
)
