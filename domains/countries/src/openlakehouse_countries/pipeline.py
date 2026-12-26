"""Countries medallion pipeline: the countries of the world and their yearly figures, from the World Bank → Bronze →
Silver → Gold (ADR-0125).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_countries.countries_raw``       countries as delivered, one set for each run that found something new
* ``brz_countries.indicators_raw``      what each figure means, in the World Bank's words
* ``brz_countries.values_raw``          values as delivered, as text, one set for each edition
* ``slv_countries.observations``        one checked value for each figure, country and year
* ``slv_countries.rejects``             values that were set aside, with the reason
* ``gld_countries.dim_country``         location dimension: name, ISO codes, region, income group, capital, coordinates
* ``gld_countries.dim_indicator``       every figure: topic, unit, definition
* ``gld_countries.fct_country_indicator`` one row for each figure, country and year, with change and rank
* ``gld_countries.fct_country_year``    one row for each country and year, with a column for each figure
"""

from __future__ import annotations

import datetime as dt
from typing import Any

import duckdb
import pyarrow as pa
from openlakehouse.config import get_settings
from openlakehouse.lakehouse.tables import conform, ensure_namespace, ensure_table
from openlakehouse.pipelines.base import DataQualityError, Join, Pipeline, Refresh, Step, StepContext, StepOutcome
from openlakehouse.quality import validate
from pyiceberg.schema import Schema
from pyiceberg.types import BooleanType, DoubleType, LongType, NestedField, StringType, TimestamptzType

from . import source
from .indicators import INDICATORS, Indicator
from .rules import COUNTRY_CONTRACT, FACT_CONTRACT, SILVER_CONTRACT
from .transforms import DIM_COUNTRY_SQL, DIM_INDICATOR_SQL, FACT_SQL, PROFILE_SQL, SILVER_SQL

COUNTRIES_RAW = "brz_countries.countries_raw"
INDICATORS_RAW = "brz_countries.indicators_raw"
VALUES_RAW = "brz_countries.values_raw"
SILVER = "slv_countries.observations"
REJECTS = "slv_countries.rejects"
DIM_COUNTRY = "gld_countries.dim_country"
DIM_INDICATOR = "gld_countries.dim_indicator"
FACT = "gld_countries.fct_country_indicator"
PROFILE = "gld_countries.fct_country_year"
SOURCE = "https://api.worldbank.org/v2"
CREDIT = "Source: World Bank, World Development Indicators, CC BY 4.0"

Column = tuple[str, Any, str]
_META: list[Column] = [
    ("_batch_id", StringType(), "Pipeline run that loaded it"),
    ("_ingested_at", TimestamptzType(), "When it was loaded (UTC)"),
]
_CODE: Column = ("country_code", StringType(), "ISO code of three letters, such as SWE. Joins to dim_country")
_YEAR: Column = ("year", LongType(), "Calendar year")


def _schema(columns: list[Column], key: int = 0) -> Schema:
    """The first ``key`` columns are required and identify a row."""
    return Schema(
        *[NestedField(i, name, kind, required=i <= key, doc=doc) for i, (name, kind, doc) in enumerate(columns, 1)],
        identifier_field_ids=list(range(1, key + 1)),
    )


def _raw(columns: tuple[str, ...]) -> Schema:
    delivered: list[Column] = [(c, StringType(), "As delivered") for c in columns]
    return _schema([*delivered, ("edition", StringType(), "Day of the World Bank's edition"), *_META])


BRONZE = {
    COUNTRIES_RAW: _raw(source.COUNTRY_COLUMNS),
    INDICATORS_RAW: _raw(source.INDICATOR_COLUMNS),
    VALUES_RAW: _raw(source.VALUE_COLUMNS),
}
SILVER_SCHEMA = _schema(
    [
        ("indicator_code", StringType(), "The World Bank's code of the figure"),
        _CODE,
        _YEAR,
        ("value", DoubleType(), "The value, in the unit of dim_indicator"),
        *_META,
    ],
    key=3,
)
REJECTS_SCHEMA = _schema(
    [
        ("indicator_code", StringType(), "Which figure"),
        ("country_code", StringType(), "Code as delivered"),
        ("country", StringType(), "Name as delivered"),
        ("year", StringType(), "Year as delivered"),
        ("value", StringType(), "Value as delivered"),
        ("reason", StringType(), "Why it was set aside"),
        *_META,
    ]
)
DIM_COUNTRY_SCHEMA = _schema(
    [
        ("country_code", StringType(), "ISO code of three letters, such as SWE. The key that the facts join to"),
        ("country_name", StringType(), "Name in English"),
        ("iso2", StringType(), "ISO code of two letters, such as SE"),
        ("is_group", BooleanType(), "A group such as World or Low income. Leave groups out of a sum over countries"),
        ("region", StringType(), "Part of the world, such as Europe & Central Asia. Empty for groups"),
        ("income_group", StringType(), "Low, Lower middle, Upper middle or High income. Empty for groups"),
        ("capital", StringType(), "Capital city"),
        ("latitude", DoubleType(), "Latitude of the capital"),
        ("longitude", DoubleType(), "Longitude of the capital"),
    ],
    key=1,
)
DIM_INDICATOR_SCHEMA = _schema(
    [
        ("indicator_code", StringType(), "The World Bank's code, such as SP.POP.TOTL. The key that the facts join to"),
        ("name", StringType(), "Name of its column in fct_country_year, such as population"),
        ("topic", StringType(), "Economy, People, Technology, or Energy and land"),
        ("unit", StringType(), "Unit of the value"),
        ("title", StringType(), "The World Bank's name of it"),
        ("definition", StringType(), "What it means, in the World Bank's words"),
        ("origin", StringType(), "Who collected it"),
        ("first_year", LongType(), "First year with a value"),
        ("last_year", LongType(), "Last year with a value"),
        ("countries", LongType(), "Countries and groups with a value"),
    ],
    key=1,
)
FACT_SCHEMA = _schema(
    [
        ("indicator_code", StringType(), "Which figure: joins to dim_indicator"),
        _CODE,
        _YEAR,
        ("value", DoubleType(), "The value, in the unit of dim_indicator"),
        ("change_1y", DoubleType(), "Change since the year before, in the same unit"),
        ("rank_in_world", LongType(), "Place among the countries that have a value in this year, 1 = largest value"),
    ],
    key=3,
)
PROFILE_SCHEMA = _schema(
    [_CODE, _YEAR, *((i.name, DoubleType(), f"{i.topic}: {i.unit}. {i.code}") for i in INDICATORS)], key=2
)


def _t(ident: str) -> str:
    return f"lakehouse.{ident}"


# ---------------------------------------------------------------------------------------------- steps
def _known(ctx: StepContext) -> dict[str, str]:
    """The newest edition of each figure in Bronze."""
    if not ctx.catalog.table_exists(VALUES_RAW):
        return {}
    rows = ctx.sql(f"SELECT indicator_code, max(edition) AS edition FROM {_t(VALUES_RAW)} GROUP BY 1").to_pylist()
    return {r["indicator_code"]: r["edition"] for r in rows}


def ingest(ctx: StepContext, transport: Any = None, wait_s: float = 1.0) -> StepOutcome:
    url, known = get_settings().world_bank_url.rstrip("/"), _known(ctx)
    values: list[dict[str, Any]] = []
    described: list[dict[str, Any]] = []
    with source.client(transport) as http:
        for i in INDICATORS:
            edition, rows = source.values(http, url, i.code, wait_s)
            if not rows:
                raise DataQualityError(f"The World Bank has no values of {i.code} ({i.name}), so it may have moved")
            if known.get(i.code) != edition:
                values += [{**r, "edition": edition} for r in rows]
                described.append({**source.indicator(http, url, i.code, wait_s), "edition": edition})
        if not values:
            ctx.log("This edition is loaded already")
            return StepOutcome(rows_in=0, rows_out=0, message="this edition is loaded already")
        edition = max(v["edition"] for v in values)
        countries = [{**c, "edition": edition} for c in source.countries(http, url, wait_s)]
    if not ctx.quality(COUNTRIES_RAW, "the source has countries", len(countries) > 0, len(countries), "> 0"):
        raise DataQualityError("The World Bank's list of countries is empty")

    ensure_namespace(ctx.catalog, "brz_countries", {"comment": f"Bronze: figures as delivered. {CREDIT}"})
    now = dt.datetime.now(dt.UTC)
    # The values go last: only they say that an edition is loaded.
    for ident, rows in ((COUNTRIES_RAW, countries), (INDICATORS_RAW, described), (VALUES_RAW, values)):
        tbl = ensure_table(ctx.catalog, ident, BRONZE[ident], properties={"comment": f"As delivered. {CREDIT}"})
        names = [f.name for f in BRONZE[ident].fields if not f.name.startswith("_")]
        data = pa.Table.from_pylist(rows, schema=pa.schema([(c, pa.string()) for c in names]))
        data = data.append_column("_batch_id", pa.array([ctx.run_id] * len(rows))).append_column(
            "_ingested_at", pa.array([now] * len(rows), pa.timestamp("us", tz="UTC"))
        )
        tbl.append(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SOURCE], list(BRONZE))
    return StepOutcome(
        rows_in=len(values), rows_out=len(values), message=f"edition of {edition}, {len(described)} figures"
    )


def _newest(ident: str, by: str) -> str:
    """The rows of the last load, for each figure on its own."""
    return (
        f"SELECT * FROM {_t(ident)} QUALIFY _ingested_at = max(_ingested_at) OVER (PARTITION BY {by})"  # noqa: S608
        if by
        else f"SELECT * FROM {_t(ident)} WHERE _ingested_at = (SELECT max(_ingested_at) FROM {_t(ident)})"
    )


def _connect(ctx: StepContext) -> duckdb.DuckDBPyConnection:
    """DuckDB with the figures that we know, the countries, and what the World Bank says about both."""
    con = duckdb.connect()
    con.register("indicators", pa.Table.from_pylist([_row(i) for i in INDICATORS]))
    con.register("countries", ctx.sql(_newest(COUNTRIES_RAW, "")))
    con.execute(f"CREATE TABLE dim_country AS {DIM_COUNTRY_SQL}")
    return con


def _row(i: Indicator) -> dict[str, Any]:
    return {"indicator_code": i.code, **{k: v for k, v in i._asdict().items() if k != "code"}}


def refine(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "slv_countries", {"comment": f"Silver: checked figures. {CREDIT}"})
    tbl = ensure_table(ctx.catalog, SILVER, SILVER_SCHEMA, properties={"comment": f"Checked figures. {CREDIT}"})
    rejects = ensure_table(
        ctx.catalog, REJECTS, REJECTS_SCHEMA, properties={"comment": "Values of the newest edition that were set aside"}
    )
    con = _connect(ctx)
    con.register("batch", ctx.sql(_newest(VALUES_RAW, "indicator_code")))
    con.execute(f"CREATE TABLE sorted AS {SILVER_SQL}")
    good = con.sql(
        "SELECT indicator_code, country_code, year, value, _batch_id, _ingested_at FROM sorted "
        "WHERE reason IS NULL ORDER BY 1, 2, 3"
    ).to_arrow_table()
    bad = con.sql(
        "SELECT indicator_code, country_code, country, raw_year AS year, raw_value AS value, reason, _batch_id, "
        "_ingested_at FROM sorted WHERE reason IS NOT NULL ORDER BY 1, 2, 4"
    ).to_arrow_table()
    n = good.num_rows + bad.num_rows
    before = ctx.sql(f"SELECT count(*) AS n FROM {_t(SILVER)}").to_pylist()[0]["n"]
    checks = [
        ctx.quality(SILVER, "less than 5% of the values set aside", bad.num_rows < 0.05 * n, bad.num_rows, f"of {n}"),
        ctx.quality(SILVER, "no values got lost", good.num_rows >= 0.95 * before, good.num_rows, f"about {before}"),
    ]
    if not all(checks):
        raise DataQualityError(f"{bad.num_rows} of {n} values broke a rule, and {before} were there before")
    if bad.num_rows:
        ctx.log(f"Set {bad.num_rows} values aside in {REJECTS}", "WARN")
    validate(ctx, SILVER, SILVER_CONTRACT, good)
    rejects.overwrite(conform(bad, rejects), snapshot_properties={"olh.run_id": ctx.run_id})
    tbl.overwrite(conform(good, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([VALUES_RAW, COUNTRIES_RAW], [SILVER, REJECTS])
    return StepOutcome(rows_in=n, rows_out=good.num_rows, message=f"{good.num_rows} values, {bad.num_rows} set aside")


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_countries", {"comment": f"Gold: countries and their yearly figures. {CREDIT}"})
    about = {
        DIM_COUNTRY: (DIM_COUNTRY_SCHEMA, "Countries of the world, and groups of them. Join on country_code"),
        DIM_INDICATOR: (DIM_INDICATOR_SCHEMA, "What each figure means, and its unit"),
        FACT: (FACT_SCHEMA, "One row for each figure, country and year, with change and rank (calculated)"),
        PROFILE: (
            PROFILE_SCHEMA,
            "One row for each country and year with a column for each figure: GDP, population, inflation and more. "
            "Join dim_country on country_code, and leave out rows with is_group",
        ),
    }
    con = _connect(ctx)
    con.register("described", ctx.sql(_newest(INDICATORS_RAW, "indicator_code")))
    con.register("observations", ctx.sql(f"SELECT * FROM {_t(SILVER)}"))
    n, cells = con.execute("SELECT count(*), count(DISTINCT (country_code, year)) FROM observations").fetchall()[0]
    built = {
        DIM_COUNTRY: con.sql("SELECT * FROM dim_country ORDER BY country_code").to_arrow_table(),
        DIM_INDICATOR: con.sql(f"{DIM_INDICATOR_SQL} ORDER BY indicator_code").to_arrow_table(),
        FACT: con.sql(f"{FACT_SQL} ORDER BY 1, 2, 3").to_arrow_table(),
        PROFILE: con.sql(f"{PROFILE_SQL} ORDER BY 1, 2").to_arrow_table(),
    }
    figures = built[DIM_INDICATOR].num_rows
    checks = [
        ctx.quality(FACT, "one row for each checked value", built[FACT].num_rows == n > 0, built[FACT].num_rows, n),
        ctx.quality(FACT, "every figure is described", figures == len(INDICATORS), figures, len(INDICATORS)),
        ctx.quality(
            PROFILE,
            "one row for each country and year",
            built[PROFILE].num_rows == cells,
            built[PROFILE].num_rows,
            cells,
        ),
    ]
    if not all(checks):
        raise DataQualityError("the facts, the figures and the countries do not fit together")
    validate(ctx, DIM_COUNTRY, COUNTRY_CONTRACT, built[DIM_COUNTRY])
    validate(ctx, FACT, FACT_CONTRACT, built[FACT])
    # Only after every check: a run that fails leaves Gold as it was. The dimensions go first, so that no fact is
    # without its country in between.
    for ident, data in built.items():
        schema, comment = about[ident]
        tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": f"{comment}. {CREDIT}"})
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SILVER, COUNTRIES_RAW, INDICATORS_RAW], list(built))
    return StepOutcome(
        rows_in=n,
        rows_out=built[FACT].num_rows,
        snapshot_id=ctx.catalog.load_table(FACT).current_snapshot().snapshot_id,
        message=f"{built[DIM_COUNTRY].num_rows} countries and groups, {figures} figures",
    )


pipeline = Pipeline(
    name="countries_medallion",
    title="Countries: Bronze → Silver → Gold",
    description="Loads 27 yearly figures of every country since 1960 from the World Bank, such as population, GDP, "
    "inflation, life expectancy and CO2, and builds a location dimension of countries and two fact tables in Gold.",
    domain="countries",
    example="Which ten countries have the highest life expectancy?",
    refresh=Refresh("20 7 * * 1"),
    joins=(
        Join(FACT, DIM_COUNTRY, "country_code"),
        Join(FACT, DIM_INDICATOR, "indicator_code"),
        Join(PROFILE, DIM_COUNTRY, "country_code"),
    ),
    topics=(
        "gdp",
        "gross domestic product",
        "world population",
        "population of",
        "largest population",
        "life expectancy",
        "unemployment",
        "inflation rate",
        "inflation in",
        "gini",
        "co2",
        "carbon dioxide",
        "renewable energy",
        "world bank",
        "development indicator",
        "government debt",
        "richest country",
        "poorest country",
        "countries of the world",
    ),
    steps=[
        Step("ingest", "Download the newest edition and append it", ingest, [SOURCE], list(BRONZE)),
        Step("refine", "Check each value, set bad ones aside", refine, [VALUES_RAW, COUNTRIES_RAW], [SILVER, REJECTS]),
        Step(
            "build_gold",
            "Build the countries, the figures and the facts",
            build_gold,
            [SILVER, COUNTRIES_RAW, INDICATORS_RAW],
            [DIM_COUNTRY, DIM_INDICATOR, FACT, PROFILE],
        ),
    ],
)
