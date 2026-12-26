"""Emissions medallion pipeline: CO2 and greenhouse gases of every country → Bronze → Silver → Gold (ADR-0163).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_emissions.areas_raw``    the file as delivered, as text, one set for each edition
* ``slv_emissions.observations`` one checked row for each country and year, in tonnes
* ``slv_emissions.rejects``      rows that were set aside, with the reason
* ``gld_emissions.dim_area``     location dimension: countries, the EU, the world, ships and planes
* ``gld_emissions.fct_area_year`` emissions by fuel, per person and as a share of the world, since 1750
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
from pyiceberg.types import DateType, DoubleType, IntegerType, LongType, NestedField, StringType, TimestamptzType

from . import source
from .rules import AREA_CONTRACT, SILVER_CONTRACT, YEAR_CONTRACT
from .transforms import AREAS, CHECKS_SQL, DIM_AREA_SQL, FIGURES, SILVER_SQL, YEAR_SQL

BRONZE = "brz_emissions.areas_raw"
SILVER = "slv_emissions.observations"
REJECTS = "slv_emissions.rejects"
DIM_AREA = "gld_emissions.dim_area"
AREA_YEAR = "gld_emissions.fct_area_year"
SOURCE = "https://ourworldindata.org/co2-and-greenhouse-gas-emissions"
CREDIT = (
    "Sources: Global Carbon Budget and Jones et al., National contributions to climate change, put together by Our "
    "World in Data (CC BY 4.0)"
)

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
        *((c, StringType(), "As delivered. Emissions in million tonnes") for c in source.COLUMNS),
        ("edition", StringType(), "Digest of the file"),
        *_META,
    ]
)
_AREA: Column = ("area_code", StringType(), "ISO code of the country, such as SWE, or WORLD, EU27, AVIATION, SHIPPING")
_YEAR: Column = ("year", IntegerType(), "Year. CO2 starts in 1750, all greenhouse gases in 1850")
_KIND: Column = (
    "kind",
    StringType(),
    "country, group (the EU), transport (international ships and planes, which belong to no country) or world. "
    "Filter on it before you rank or add up",
)
_TONNES: dict[str, str] = {
    "co2_tonnes": "CO2 from burning coal, oil and gas and from industry, tonnes. Without land use",
    "coal_tonnes": "Part of co2_tonnes from coal",
    "oil_tonnes": "Part of co2_tonnes from oil",
    "gas_tonnes": "Part of co2_tonnes from natural gas",
    "cement_tonnes": "Part of co2_tonnes from making cement",
    "flaring_tonnes": "Part of co2_tonnes from gas that is burnt at wells",
    "other_tonnes": "Part of co2_tonnes from other industry",
    "land_use_tonnes": "CO2 from land use, such as cut forests, tonnes. Not in co2_tonnes. Negative: more was taken up",
    "consumption_tonnes": "CO2 of what people consume: with imports, without exports, tonnes. Since 1990, a year late",
    "cumulative_tonnes": "All co2_tonnes since 1750 to this year. Never add up over years",
    "greenhouse_gases_tonnes": "All greenhouse gases with land use, as tonnes of CO2 (CO2 equivalents). A year late",
    "methane_tonnes": "Part of the greenhouse gases that is methane, as tonnes of CO2",
    "nitrous_oxide_tonnes": "Part of the greenhouse gases that is nitrous oxide, as tonnes of CO2",
}
assert tuple(_TONNES) == FIGURES
_WARMING: Column = (
    "warming_celsius",
    DoubleType(),
    "How much warmer the world is by all gases of this area since 1850, degrees. A year late. Never add up over years",
)
_POPULATION: Column = ("population", LongType(), "People. Empty for ships and planes")
SILVER_SCHEMA = _schema(
    [
        _AREA,
        _YEAR,
        ("area_name", StringType(), "Name"),
        _KIND,
        _POPULATION,
        *((name, DoubleType(), doc) for name, doc in _TONNES.items()),
        _WARMING,
        *_META,
    ],
    key=2,
)
REJECTS_SCHEMA = _schema(
    [
        ("area_name", StringType(), "Area as delivered"),
        ("year", StringType(), "Year as delivered"),
        ("reason", StringType(), "Why it was set aside"),
        *_META,
    ]
)
GOLD: dict[str, tuple[Schema, str]] = {
    DIM_AREA: (
        _schema(
            [
                _AREA,
                ("area_name", StringType(), "Name, such as Sweden or European Union (27)"),
                _KIND,
                ("country_code", StringType(), "ISO code of three letters. Empty for what is no country"),
                ("first_year", IntegerType(), "First year with CO2"),
                ("last_year", IntegerType(), "Newest year with CO2"),
            ],
            key=1,
        ),
        f"Countries with their emissions, the EU, the world, and international ships and planes. {CREDIT}",
    ),
    AREA_YEAR: (
        _schema(
            [
                _AREA,
                _YEAR,
                ("year_end", DateType(), "Last day of the year"),
                ("co2_tonnes", DoubleType(), _TONNES["co2_tonnes"]),
                ("co2_change_pct", DoubleType(), "co2_tonnes compared with a year before, %"),
                ("co2_per_person_tonnes", DoubleType(), "co2_tonnes for each person. Never add up or average"),
                ("share_of_world_pct", DoubleType(), "Share of co2_tonnes of the world, %"),
                *((name, DoubleType(), doc) for name, doc in _TONNES.items() if name != "co2_tonnes"),
                (
                    "consumption_vs_co2_pct",
                    DoubleType(),
                    "consumption_tonnes compared with co2_tonnes, %: above 0, others emit for what people here consume",
                ),
                (
                    "greenhouse_gases_per_person_tonnes",
                    DoubleType(),
                    "greenhouse_gases_tonnes for each person. Never add up or average",
                ),
                _WARMING,
                _POPULATION,
            ],
            key=2,
        ),
        "Emissions of each country and year since 1750, by fuel, per person and by what people consume. Join dim_area "
        f"on area_code and take kind = 'country' to rank or add up. {CREDIT}; changes and shares are calculated here",
    ),
}


def _t(ident: str) -> str:
    return f"lakehouse.{ident}"


# ---------------------------------------------------------------------------------------------- steps
def ingest(ctx: StepContext, wait_s: float = 1.0) -> StepOutcome:
    ensure_namespace(ctx.catalog, "brz_emissions", {"comment": f"Bronze: emissions as delivered. {CREDIT}"})
    tbl = ensure_table(ctx.catalog, BRONZE, BRONZE_SCHEMA, properties={"comment": f"As delivered. {CREDIT}"})
    newest = ctx.sql(f"SELECT arg_max(edition, _ingested_at) AS edition FROM {_t(BRONZE)}").to_pylist()  # noqa: S608
    with source.client() as http:
        digest, rows = source.fetch(http, get_settings().emissions_url.rstrip("/"), wait_s)
    n = rows.num_rows
    if not ctx.quality(BRONZE, "the file has rows", n > 0, n, "> 0"):
        raise DataQualityError("the file of emissions has no rows")
    if newest and newest[0]["edition"] == digest:
        ctx.log("This edition is loaded already")
        return StepOutcome(rows_in=0, rows_out=0, message="this edition is loaded already")
    now = pa.scalar(dt.datetime.now(dt.UTC), pa.timestamp("us", tz="UTC"))
    for name, value in (("edition", digest), ("_batch_id", ctx.run_id), ("_ingested_at", now)):
        rows = rows.append_column(name, pa.repeat(value, n))
    tbl.append(conform(rows, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SOURCE], [BRONZE])
    return StepOutcome(rows_in=n, rows_out=n, message=f"{n} rows")


def refine(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "slv_emissions", {"comment": f"Silver: checked emissions. {CREDIT}"})
    tbl = ensure_table(ctx.catalog, SILVER, SILVER_SCHEMA, properties={"comment": f"Checked emissions. {CREDIT}"})
    rejects = ensure_table(
        ctx.catalog, REJECTS, REJECTS_SCHEMA, properties={"comment": "Rows of the newest edition that were set aside"}
    )
    con = duckdb.connect()
    con.register(
        "areas",
        pa.table(
            {
                "area_name": list(AREAS),
                "area_code": [code for code, _ in AREAS.values()],
                "kind": [kind for _, kind in AREAS.values()],
            }
        ),
    )
    newest = f"SELECT max(_ingested_at) FROM {_t(BRONZE)}"  # noqa: S608
    con.register("batch", ctx.sql(f"SELECT * FROM {_t(BRONZE)} WHERE _ingested_at = ({newest})"))  # noqa: S608
    con.execute(f"CREATE TABLE sorted AS {SILVER_SQL}")
    good = con.sql(
        "SELECT * EXCLUDE (reason, raw_year) FROM sorted WHERE reason IS NULL ORDER BY area_code, year"
    ).to_arrow_table()
    bad = con.sql(
        "SELECT area_name, raw_year AS year, reason, _batch_id, _ingested_at FROM sorted WHERE reason IS NOT NULL "
        "ORDER BY 1, 2"
    ).to_arrow_table()
    n = good.num_rows + bad.num_rows
    before = ctx.sql(f"SELECT count(*) AS n FROM {_t(SILVER)}").to_pylist()[0]["n"]
    checks = [
        ctx.quality(SILVER, "less than 1% of the rows set aside", bad.num_rows < 0.01 * n, bad.num_rows, f"of {n}"),
        ctx.quality(SILVER, "no rows got lost", good.num_rows >= 0.95 * before, good.num_rows, f"about {before}"),
    ]
    if not all(checks):
        raise DataQualityError(f"{bad.num_rows} of {n} rows broke a rule, and {before} were there before")
    if bad.num_rows:
        ctx.log(f"Set {bad.num_rows} rows aside in {REJECTS}", "WARN")
    validate(ctx, SILVER, SILVER_CONTRACT, good)
    for table, data in ((rejects, bad), (tbl, good)):
        table.overwrite(conform(data, table), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([BRONZE], [SILVER, REJECTS])
    return StepOutcome(rows_in=n, rows_out=good.num_rows, message=f"{good.num_rows} rows, {bad.num_rows} set aside")


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_emissions", {"comment": f"Gold: emissions of countries. {CREDIT}"})
    con = duckdb.connect()
    con.register("observations", ctx.sql(f"SELECT * FROM {_t(SILVER)}"))
    con.execute(f"CREATE TABLE areas AS {DIM_AREA_SQL}")
    built = {
        DIM_AREA: con.sql("SELECT * FROM areas ORDER BY 1").to_arrow_table(),
        AREA_YEAR: con.sql(
            f"{YEAR_SQL} AND o.area_code IN (SELECT area_code FROM areas) ORDER BY 1, 2"
        ).to_arrow_table(),
    }
    ((years, off, rows, fuels_off, countries),) = con.execute(CHECKS_SQL).fetchall()
    checks = [
        ctx.quality(AREA_YEAR, "countries, ships and planes add up to the world", years > 0 and off == 0, off, 0),
        ctx.quality(
            AREA_YEAR,
            "the fuels add up to the total",
            fuels_off <= 0.01 * rows,
            f"{fuels_off} of {rows} do not",
            "at most 1%",
        ),
        ctx.quality(AREA_YEAR, "the newest year has every country", (countries or 0) >= 200, countries, ">= 200"),
    ]
    if not all(checks):
        raise DataQualityError("the emissions of the countries, the fuels and the world do not fit together")
    validate(ctx, DIM_AREA, AREA_CONTRACT, built[DIM_AREA])
    validate(ctx, AREA_YEAR, YEAR_CONTRACT, built[AREA_YEAR])
    # Only after every check: a run that fails leaves Gold as it was. The dimension goes first, so that no fact is
    # without its area in between.
    for ident, data in built.items():
        schema, comment = GOLD[ident]
        tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": comment})
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SILVER], list(built))
    return StepOutcome(
        rows_in=rows,
        rows_out=built[AREA_YEAR].num_rows,
        snapshot_id=ctx.catalog.load_table(AREA_YEAR).current_snapshot().snapshot_id,
        message=f"{built[DIM_AREA].num_rows} areas, {built[AREA_YEAR].num_rows} years of an area",
    )


pipeline = Pipeline(
    name="emissions_medallion",
    title="CO2 and greenhouse gases of countries: Bronze → Silver → Gold",
    description="Loads the emissions of all countries since 1750 from the Global Carbon Budget: by fuel, for each "
    "person and by what people consume, with methane and the warming of each country. Builds a location dimension of "
    "countries, the EU, the world, ships and planes in Gold.",
    domain="emissions",
    example="Which countries emit the most CO2 per person?",
    refresh=Refresh("20 8 * * 4"),
    headlines=(
        Headline(
            "CO2 emissions of the world",
            AREA_YEAR,
            "co2_tonnes",
            "year_end",
            "tonnes",
            "area_code = 'WORLD'",
        ),
    ),
    joins=(
        Join(AREA_YEAR, DIM_AREA, "area_code"),
        Join(DIM_AREA, "gld_countries.dim_country", "country_code"),
    ),
    topics=(
        "co2",
        "carbon",
        "emission",
        "emissions",
        "greenhouse gas",
        "greenhouse gases",
        "methane",
        "climate change",
        "global warming",
        "emit",
        "emits",
    ),
    steps=[
        Step("ingest", "Download the file and append a new edition", ingest, [SOURCE], [BRONZE]),
        Step("refine", "Check each row, set bad ones aside", refine, [BRONZE], [SILVER, REJECTS]),
        Step("build_gold", "Build the areas and their years", build_gold, [SILVER], [DIM_AREA, AREA_YEAR]),
    ],
)
