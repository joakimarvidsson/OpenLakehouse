"""People of every country since 1950 and until 2100: World Population Prospects → Bronze → Silver → Gold (ADR-0240).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_population.indicators_raw``   each area, variant and year of the files, as delivered
* ``brz_population.ages_raw``         people by age group of five years, as delivered
* ``slv_population.area_year``        typed, one row for each area, variant and year
* ``gld_population.dim_area``         the world, regions, their parts, income groups and countries
* ``gld_population.fct_area``         one row for each area: now, 1950, 2050, 2100, and when it has the most people
* ``gld_population.fct_area_year``    people, births, deaths, migration, life expectancy and ages by year
* ``gld_population.fct_age_year``     people by age group and year
* ``gld_population.fct_scenario_year``  the forecast if more or fewer are born, or nobody moves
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
    DoubleType,
    IntegerType,
    LongType,
    NestedField,
    StringType,
    TimestamptzType,
)

from . import rules, source
from . import transforms as sql

RAW, RAW_AGES = "brz_population.indicators_raw", "brz_population.ages_raw"
SILVER = "slv_population.area_year"
AREA, SUMMARY, AREA_YEAR = "gld_population.dim_area", "gld_population.fct_area", "gld_population.fct_area_year"
AGE_YEAR, SCENARIO = "gld_population.fct_age_year", "gld_population.fct_scenario_year"
SOURCE = "https://population.un.org/wpp"
CREDIT = (
    "Source: United Nations, Department of Economic and Social Affairs, Population Division, World Population "
    "Prospects, CC BY 3.0 IGO, changed: rounded to people, and shares and ranks worked out"
)
TOLERANCE = 0.001  # share by which the countries together, or the ages, may miss the total

Column = tuple[str, Any, str]
_TEXT, _INT, _LONG, _NUM, _YES = StringType(), IntegerType(), LongType(), DoubleType(), BooleanType()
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


def _raw(columns: tuple[str, ...]) -> Schema:
    return _schema(
        [
            ("file", _TEXT, "File it came from"),
            ("mark", _TEXT, "Date and size of the file. The files are read again when one changes"),
            *((c.lower(), _TEXT, f"{c}, as delivered") for c in (*source.AREA, *columns)),
            *_META,
        ]
    )


_CODE: Column = (
    "area_code",
    _INT,
    "Number of the area at the UN, such as 566 (Nigeria) or 900 (World). Joins to dim_area",
)
_YEAR: Column = ("year", _INT, "Year from 1950 to 2100, on July 1st")
_NAME: Column = ("area", _TEXT, "Name, such as Nigeria, Western Africa or World")
_KIND: Column = (
    "kind",
    _TEXT,
    "country, world, region (Africa), subregion (Western Africa) or income_group. Filter on one: they overlap",
)
_COUNTRY: Column = ("country_code", _TEXT, "ISO code of three letters, such as NGA. Empty for groups")
_FORECAST: Column = ("is_forecast", _YES, "The UN's forecast, and no estimate of the past")

SILVER_SCHEMA = _schema(
    [
        ("area_code", _INT, "Number of the area at the UN"),
        ("variant", _TEXT, "Medium (estimates and the most likely forecast), a limit of it (PI), or a scenario"),
        _YEAR,
        ("population", _LONG, "People"),
        ("men", _LONG, "Men and boys"),
        ("women", _LONG, "Women and girls"),
        ("people_per_km2", _NUM, "People for each square kilometre of land"),
        ("median_age", _NUM, "Half of the people are younger"),
        ("births", _LONG, "Children born in the year"),
        ("births_per_woman", _NUM, "Children for each woman over her life, at the rates of the year"),
        ("deaths", _LONG, "Deaths in the year"),
        ("life_expectancy", _NUM, "Years a newborn would live at the death rates of the year"),
        ("life_expectancy_men", _NUM, "The same for men"),
        ("life_expectancy_women", _NUM, "The same for women"),
        ("infant_deaths_per_1k", _NUM, "Deaths before the first birthday for 1,000 births"),
        ("net_migration", _LONG, "People who moved in, without those who moved out"),
        *_META,
    ],
    key=3,
)
_BIRTHS_PER_WOMAN: Column = (
    "births_per_woman",
    _NUM,
    "Children for each woman over her life, at the rates of the year. About 2.1 keep the number of people",
)
_MEDIAN: Column = ("median_age", _NUM, "Median age: half of the people are younger")
_LOW, _HIGH = "The number is higher than this with a chance of", "The number is lower than this with a chance of"
# Table: columns, how many are the key, comment, contract
GOLD: dict[str, tuple[Schema, str, Any]] = {
    ident: (_schema(columns, key), f"{comment}. {CREDIT}", contract)
    for ident, columns, key, comment, contract in (
        (
            AREA,
            [
                ("area_code", _INT, "Number of the area at the UN"),
                _NAME,
                _KIND,
                ("country_code", _TEXT, "ISO code of three letters, such as NGA. Joins to gld_countries.dim_country"),
                ("subregion", _TEXT, "Part of the region, such as Western Africa"),
                ("region", _TEXT, "Africa, Asia, Europe, Latin America and the Caribbean, Northern America or Oceania"),
            ],
            1,
            "Where people live: 237 countries and areas, regions, their parts, income groups and the world",
            rules.AREA,
        ),
        (
            SUMMARY,
            [
                _CODE,
                _NAME,
                _KIND,
                _COUNTRY,
                ("region", _TEXT, "Region of the country, such as Africa"),
                ("year_now", _INT, "The year of the columns that end in _now, and of those without a year"),
                ("population_now", _LONG, "People in year_now"),
                ("rank_now", _INT, "1 is the country with the most people. Empty for groups"),
                ("population_1950", _LONG, "People in 1950"),
                ("population_2050", _LONG, "People in 2050, most likely"),
                ("population_2050_low_95", _LONG, f"{_LOW} 97.5%"),
                ("population_2050_high_95", _LONG, f"{_HIGH} 97.5%"),
                ("rank_2050", _INT, "1 is the country with the most people in 2050"),
                ("population_2100", _LONG, "People in 2100, most likely"),
                ("population_2100_low_95", _LONG, f"{_LOW} 97.5%"),
                ("population_2100_high_95", _LONG, f"{_HIGH} 97.5%"),
                ("change_to_2050_pct", _NUM, "People in 2050 compared with now, %"),
                ("change_to_2100_pct", _NUM, "People in 2100 compared with now, %"),
                ("peak_year", _INT, "Year with the most people from 1950 to 2100. 2100: it may grow on after that"),
                ("peak_population", _LONG, "People in peak_year"),
                ("is_past_peak", _YES, "peak_year is over: the number of people falls, or never reaches it again"),
                (
                    "more_deaths_than_births_from",
                    _INT,
                    "Year from which more die than are born in every year until 2100. Empty: not before 2100",
                ),
                _BIRTHS_PER_WOMAN,
                ("life_expectancy", _NUM, "Years a newborn would live at the death rates of year_now"),
                _MEDIAN,
                ("median_age_2050", _NUM, "Median age in 2050"),
                ("aged_65_pct", _NUM, "People of 65 or more, % of all"),
                ("aged_65_pct_2050", _NUM, "People of 65 or more in 2050, % of all"),
            ],
            1,
            "The population of each country, region and the world in one row: now, in 1950, 2050 and 2100, when it is "
            "highest, and how old people are. To rank or compare countries, start here",
            rules.SUMMARY,
        ),
        (
            AREA_YEAR,
            [
                _CODE,
                _YEAR,
                _NAME,
                _KIND,
                _COUNTRY,
                _FORECAST,
                ("population", _LONG, "People, for a forecast the most likely number"),
                ("population_low_95", _LONG, f"{_LOW} 97.5%. Only for forecasts"),
                ("population_low_80", _LONG, f"{_LOW} 90%. Only for forecasts"),
                ("population_high_80", _LONG, f"{_HIGH} 90%. Only for forecasts"),
                ("population_high_95", _LONG, f"{_HIGH} 97.5%. Only for forecasts"),
                ("rank_in_world", _INT, "1 is the country with the most people in the year. Empty for groups"),
                ("change_1y_pct", _NUM, "People compared with a year before, %"),
                ("people_per_km2", _NUM, "People for each square kilometre of land"),
                ("births", _LONG, "Children born in the year"),
                ("deaths", _LONG, "Deaths in the year"),
                ("births_minus_deaths", _LONG, "Below zero: more died than were born"),
                ("net_migration", _LONG, "People who moved in, without those who moved out. Below zero: more left"),
                _BIRTHS_PER_WOMAN,
                ("life_expectancy", _NUM, "Years a newborn would live at the death rates of the year"),
                ("life_expectancy_men", _NUM, "The same for men"),
                ("life_expectancy_women", _NUM, "The same for women"),
                ("infant_deaths_per_1k", _NUM, "Deaths before the first birthday for 1,000 births"),
                _MEDIAN,
                ("aged_under_15_pct", _NUM, "Children under 15, % of all"),
                ("aged_15_to_64_pct", _NUM, "People of working age, 15 to 64, % of all"),
                ("aged_65_pct", _NUM, "People of 65 or more, % of all"),
                ("old_for_100_of_working_age", _NUM, "People of 65 or more for each 100 aged 15 to 64"),
            ],
            2,
            "People, births, deaths, migration, life expectancy and ages of each country, region and the world in each "
            "year from 1950 to 2100, with the limits of the forecast",
            rules.AREA_YEAR,
        ),
        (
            AGE_YEAR,
            [
                _CODE,
                _YEAR,
                ("age_from", _INT, "First age of the group: 0, 5, 10 and so on to 100"),
                ("age_group", _TEXT, "Ages, such as 25-29 or 100+"),
                _NAME,
                _KIND,
                _COUNTRY,
                _FORECAST,
                ("people", _LONG, "People of this age"),
                ("men", _LONG, "Men and boys of this age"),
                ("women", _LONG, "Women and girls of this age"),
                ("pct", _NUM, "% of all people of the area in the year"),
            ],
            3,
            "People by age group of five years, for each country, region and the world in each year from 1950 to 2100. "
            "For a population pyramid",
            rules.AGE_YEAR,
        ),
        (
            SCENARIO,
            [
                _CODE,
                (
                    "scenario",
                    _TEXT,
                    "most likely, more births (half a child more for each woman), fewer births (half a child less), "
                    "births per woman stay (as they are now) or no migration. Filter on one",
                ),
                _YEAR,
                _NAME,
                _KIND,
                _COUNTRY,
                ("population", _LONG, "People"),
                _BIRTHS_PER_WOMAN,
                _MEDIAN,
            ],
            3,
            "The forecast of the population until 2100 in five scenarios: what if more or fewer children are born, or "
            "nobody moves to another country",
            rules.SCENARIO,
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
    ensure_namespace(ctx.catalog, "brz_population", {"comment": f"Bronze: population, as delivered. {CREDIT}"})
    tables = {
        ident: ensure_table(ctx.catalog, ident, _raw(columns), properties={"comment": f"{what}. {CREDIT}"})
        for ident, columns, what in (
            (RAW, source.FIGURES, "Each area, variant and year of the files, as delivered"),
            (RAW_AGES, source.AGES, "People by age group, as delivered"),
        )
    }
    base = get_settings().population_url.rstrip("/")
    with client(transport) as http:
        edition = source.newest(http, base, wait_s)
        known = {
            r["file"]: r["mark"]
            for ident in tables
            for r in ctx.sql(f"SELECT DISTINCT file, mark FROM {_t(ident)}").to_pylist()  # noqa: S608
        }
        ctx.lineage([SOURCE], list(tables))
        if known == edition.marks:
            return StepOutcome(rows_in=0, rows_out=0, message=f"The edition of {edition.year} is here already")
        rows = source.rows(http, base, edition, wait_s)
    con = duckdb.connect()
    con.register("marks", pa.table({"file": list(edition.marks), "mark": list(edition.marks.values())}))
    for tbl, data in zip(tables.values(), rows, strict=True):
        con.register("data", data)
        marked = con.sql("SELECT data.*, mark FROM data JOIN marks USING (file)").to_arrow_table()
        tbl.overwrite(conform(_stamped(marked, ctx.run_id), tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    n = sum(data.num_rows for data in rows)
    return StepOutcome(rows_in=n, rows_out=n, message=f"The edition of {edition.year}, {n:,} rows")


def _read(ctx: StepContext) -> duckdb.DuckDBPyConnection:
    """The rows of Bronze with types, and the first year of the forecast."""
    con = duckdb.connect()
    con.register("indicators", ctx.sql(f"SELECT * EXCLUDE (_batch_id, _ingested_at) FROM {_t(RAW)}"))  # noqa: S608
    con.register("ages", ctx.sql(f"SELECT * EXCLUDE (_batch_id, _ingested_at) FROM {_t(RAW_AGES)}"))  # noqa: S608
    con.execute(f"CREATE TABLE typed AS {sql.AREA_YEAR_SILVER}")
    con.execute(f"CREATE TABLE ages_typed AS {sql.AGE_YEAR_SILVER}")
    con.execute(f"CREATE TABLE dim_area AS {sql.AREA_SQL}")
    # The scenarios begin where the estimates end.
    con.execute("CREATE TABLE edition AS SELECT min(year) AS first_forecast FROM typed WHERE variant <> 'Medium'")
    return con


def refine(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "slv_population", {"comment": f"Silver: population, typed. {CREDIT}"})
    comment = f"Each area by variant and year. {CREDIT}"
    tbl = ensure_table(ctx.catalog, SILVER, SILVER_SCHEMA, properties={"comment": comment})
    con = _read(ctx)
    ((twice, gaps, empty),) = con.sql(
        "SELECT sum(n - years)::BIGINT, count(*) FILTER (last - first + 1 <> years), sum(lacking)::BIGINT FROM (SELECT "
        "count(*) AS n, count(DISTINCT year) AS years, min(year) AS first, max(year) AS last, "
        "count(*) FILTER (population IS NULL) AS lacking FROM typed GROUP BY area_code, variant)"
    ).fetchall()
    ((apart,),) = con.sql(
        "SELECT max(abs(countries / world - 1)) FROM (SELECT year, sum(population) FILTER (kind = 'country') AS "
        "countries, sum(population) FILTER (kind = 'world') AS world FROM typed JOIN dim_area USING (area_code) "
        "WHERE variant = 'Medium' GROUP BY 1)"
    ).fetchall()
    ((ages_apart, no_ages),) = con.sql(
        "SELECT max(abs(a.people / t.population - 1)), count(*) FILTER (a.people IS NULL) FROM typed t LEFT JOIN "
        "(SELECT area_code, year, sum(people) AS people FROM ages_typed GROUP BY ALL) a USING (area_code, year) "
        "WHERE variant = 'Medium' AND population > 100000"
    ).fetchall()
    sums, ages = apart is not None and apart <= TOLERANCE, ages_apart is not None and ages_apart <= TOLERANCE
    checks = [
        ctx.quality(SILVER, "one row for each area, variant and year", twice == 0, twice, 0),
        ctx.quality(SILVER, "no year is missing", gaps == 0 and empty == 0, gaps + empty, 0),
        ctx.quality(SILVER, "the countries together are the world", sums, apart, TOLERANCE),
        ctx.quality(SILVER, "the ages together are all people", ages, ages_apart, TOLERANCE),
    ]
    ctx.quality(SILVER, "ages are known for all areas", no_ages == 0, no_ages, 0, warn_only=True)
    if not all(checks):
        raise DataQualityError(
            f"{twice} rows are there twice, {gaps} areas lack a year, {empty} rows have no population, the countries "
            f"together miss the world by a share of {apart}, and the ages miss all people by {ages_apart}"
        )
    rows = con.sql("SELECT * FROM typed ORDER BY area_code, variant, year").to_arrow_table()
    tbl.overwrite(conform(_stamped(rows, ctx.run_id), tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([RAW], [SILVER])
    return StepOutcome(rows_in=rows.num_rows, rows_out=rows.num_rows, message=f"{rows.num_rows:,} rows")


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_population", {"comment": f"Gold: people by area, 1950 to 2100. {CREDIT}"})
    con = _read(ctx)
    con.execute(f"CREATE TABLE fct_area_year AS {sql.YEAR_SQL}")
    now = min(dt.date.today().year, 2100)
    queries = {
        AREA: "SELECT * FROM dim_area",
        SUMMARY: sql.SUMMARY_SQL.format(now=now),
        AREA_YEAR: "SELECT * FROM fct_area_year",
        AGE_YEAR: sql.AGE_SQL,
        SCENARIO: sql.SCENARIO_SQL,
    }
    ready = {ident: con.sql(query).to_arrow_table() for ident, query in queries.items()}
    # Everything is checked before the first table changes.
    for ident, data in ready.items():
        validate(ctx, ident, GOLD[ident][2], data)
    for ident, data in ready.items():
        schema, comment, _ = GOLD[ident]
        tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": comment})
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([RAW, RAW_AGES], list(GOLD))
    ((people, peak),) = con.sql(
        "SELECT max(population) FILTER (year = 2050), arg_max(year, population) FROM fct_area_year WHERE kind = 'world'"
    ).fetchall()
    n = sum(data.num_rows for data in ready.values())
    message = f"{people / 1e9:.2f} billion people in 2050, and the most in {peak}"
    return StepOutcome(
        rows_in=n,
        rows_out=n,
        snapshot_id=ctx.catalog.load_table(AREA_YEAR).current_snapshot().snapshot_id,
        message=message,
    )


pipeline = Pipeline(
    name="population_medallion",
    title="Population of the world to 2100: Bronze → Silver → Gold",
    description="Loads the World Population Prospects of the United Nations: people, births, deaths, migration, life "
    "expectancy and ages of 237 countries and areas in each year since 1950, and the forecast to 2100 with its limits "
    "and five scenarios. Builds a location dimension of areas, one row for each area with its peak year, and tables by "
    "year, age and scenario in Gold.",
    domain="population",
    example="How many people will live in Nigeria in 2050?",
    refresh=Refresh("50 10 * * 2"),
    joins=(
        *(Join(t, AREA, "area_code") for t in (SUMMARY, AREA_YEAR, AGE_YEAR, SCENARIO)),
        Join(AREA, "gld_countries.dim_country", "country_code"),
    ),
    topics=(
        "population forecast",
        "population projection",
        "population pyramid",
        "population of the world",
        "world population",
        "world's population",
        "will live",
        "people live in 2",
        "population in 2",
        "population peak",
        "shrinking population",
        "births per woman",
        "children per woman",
        "fertility",
        "more deaths than births",
        "aging",
        "ageing",
        "old age",
        "people over 65",
    ),
    steps=[
        Step("ingest", "Download the newest edition", ingest, [SOURCE], [RAW, RAW_AGES]),
        Step("refine", "Check that countries and ages add up to all people", refine, [RAW, RAW_AGES], [SILVER]),
        Step("build_gold", "Work out shares, ranks, peaks and scenarios", build_gold, [RAW, RAW_AGES], list(GOLD)),
    ],
)
