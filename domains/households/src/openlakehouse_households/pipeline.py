"""How Americans live: rent, incomes, jobs, homes, commutes and schooling by state, city and county → Bronze → Silver →
Gold (ADR-0232).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_households.survey_raw``        the needed columns of each edition as delivered, as text
* ``slv_households.estimates``         typed: the estimate and its margin for each area, edition and part
* ``gld_households.fct_usa_year``, ``fct_state_year``, ``fct_city_year``, ``fct_metro_year``   each year since 2021
* ``gld_households.fct_county_year``   every county, five years together
"""

from __future__ import annotations

from typing import Any

import duckdb
import pyarrow as pa
from openlakehouse.config import get_settings
from openlakehouse.lakehouse.tables import conform, ensure_namespace, ensure_table
from openlakehouse.pipelines import us_states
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
from pyiceberg.expressions import EqualTo
from pyiceberg.schema import Schema
from pyiceberg.types import BooleanType, DoubleType, IntegerType, LongType, NestedField, StringType, TimestamptzType

from . import rules, source
from . import transforms as sql

RAW, ESTIMATES = "brz_households.survey_raw", "slv_households.estimates"
GOLD = {area: f"gld_households.fct_{area}_year" for area in sql.KEYS}
SOURCE = "https://www2.census.gov/programs-surveys/acs"
CREDIT = "Source: American Community Survey, US Census Bureau"
COUNTIES = 3100  # there are about 3,144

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


_AREA: list[Column] = [
    ("area", _TEXT, "usa, state, county, city or metro"),
    ("place", _TEXT, "Code of the area, as the Bureau numbers them"),
]
_EDITION: list[Column] = [
    ("year", _INT, "Year of the edition, the last one if it is about five"),
    ("years", _INT, "How many years the edition is about: 1 or 5"),
]
RAW_SCHEMA = _schema(
    [
        ("edition", _TEXT, "Year and number of years, such as 2025-1"),
        ("version", _TEXT, "When the Bureau wrote the files"),
        *_EDITION,
        *_AREA,
        ("name", _TEXT, "Name of the area"),
        ("part", _TEXT, "Short name of what is counted"),
        ("label", _TEXT, "What the column means, in the words of the Bureau"),
        ("estimate", _TEXT, "As delivered"),
        ("margin", _TEXT, "Margin of error, as delivered"),
        *_META,
    ]
)
SILVER_SCHEMA = _schema(
    [
        *_AREA,
        *_EDITION,
        ("part", _TEXT, "Short name of what is counted"),
        ("name", _TEXT, "Name of the area"),
        ("estimate", _NUM, "Estimate. Empty: the Bureau does not know it well enough"),
        ("margin", _NUM, "Margin of error, plus or minus, 90% sure. Empty for sums of columns"),
        *_META,
    ],
    key=5,
)
_YEAR: Column = ("year", _INT, "Year")
_STATE_CODE: Column = ("state_code", _TEXT, "State, two letters")
_PLACES: dict[str, list[Column]] = {
    "usa": [_YEAR],
    "state": [_STATE_CODE, _YEAR, ("state", _TEXT, "State such as Texas")],
    "county": [
        ("county_code", _TEXT, "County, five digits (FIPS)"),
        ("year", _INT, "Last of the five years. 2024 is about 2020 to 2024 together"),
        ("county", _TEXT, "County and state such as Travis, Texas"),
        _STATE_CODE,
    ],
    "city": [
        ("city_code", _TEXT, "City, seven digits (FIPS): state and place"),
        _YEAR,
        ("city", _TEXT, "City and state such as Austin, Texas"),
        _STATE_CODE,
    ],
    "metro": [
        ("metro_code", _TEXT, "Metro area, five digits (CBSA)"),
        _YEAR,
        ("metro", _TEXT, "Large cities and states, such as Austin-Round Rock-San Marcos, TX"),
        ("is_metro", _YES, "False for a smaller one, called micro area"),
    ],
}
_KIND = {"count": _LONG, "usd": _LONG, "pct": _NUM, "number": _NUM}
_CHANGES: list[Column] = [
    ("rent_change_pct", _NUM, "Rent against the year before, %"),
    ("rent_change_is_clear", _YES, "The change is larger than the margins of error"),
    ("household_income_change_pct", _NUM, "Income against the year before, %. Not adjusted for inflation"),
    ("household_income_change_is_clear", _YES, "The change is larger than the margins of error"),
]
_WHAT = (
    "how people live: rent that tenants pay, household income, poverty, people out of work, value and kind of homes, "
    "way to work, schooling, health insurance, immigrants, internet"
)
_COMMENTS = {
    "usa": f"The USA by year since 2021, {_WHAT}",
    "state": f"US states by year since 2021, {_WHAT}",
    "county": f"Every US county, five years together, {_WHAT}. Editions overlap, so do not compare one with the next. "
    "For large areas the tables of states, cities and metro areas are newer",
    "city": f"US cities of 65,000 people or more by year since 2021, {_WHAT}",
    "metro": f"US metro areas of 65,000 people or more by year since 2021, {_WHAT}",
}


def _gold_schema(area: str) -> Schema:
    figures = [(f.name, _KIND[f.kind], f.doc) for f in sql.FIGURES]
    columns = [*_PLACES[area], *figures, *([] if area == "county" else _CHANGES)]
    return _schema(columns, key=1 if area == "usa" else 2)


def _stamped(ctx: StepContext, rows: pa.Table, **constant: Any) -> pa.Table:
    con = duckdb.connect()
    con.register("rows", rows)
    values = ", ".join(f"${name} AS {name}" for name in constant)
    return con.execute(
        f"SELECT {values + ', ' if values else ''}*, $batch AS _batch_id, now() AS _ingested_at FROM rows",  # noqa: S608
        {**constant, "batch": ctx.run_id},
    ).to_arrow_table()


def first_year(params: dict[str, Any]) -> int:
    year = int(params.get("first_year", source.FIRST_YEAR))
    if year < source.FIRST_YEAR:
        raise ValueError(f"first_year must be {source.FIRST_YEAR} or later: older editions have another format")
    return year


def ingest(ctx: StepContext, transport: Any = None, wait_s: float = 1.0) -> StepOutcome:
    first = first_year(ctx.params)
    ensure_namespace(ctx.catalog, "brz_households", {"comment": f"Bronze: the survey as delivered. {CREDIT}"})
    tbl = ensure_table(ctx.catalog, RAW, RAW_SCHEMA, properties={"comment": f"As delivered. {CREDIT}"})
    known = {
        (r["edition"], r["version"])
        for r in ctx.sql(f"SELECT DISTINCT edition, version FROM {_t(RAW)}").to_pylist()  # noqa: S608
    }
    url, n, new = get_settings().households_url.rstrip("/"), 0, []
    with source.client(transport) as http:
        for e in source.editions(http, url, first, wait_s):
            if (e.name, e.version) in known:
                continue
            rows = source.load(http, url, e, wait_s)
            of_edition = {"edition": e.name, "version": e.version, "year": e.year, "years": e.years}
            tbl.overwrite(
                conform(_stamped(ctx, rows, **of_edition), tbl),
                overwrite_filter=EqualTo("edition", e.name),
                snapshot_properties={"olh.run_id": ctx.run_id},
            )
            n += rows.num_rows
            new.append(e.name)
            ctx.log(f"Edition {e.name}: {rows.num_rows} rows")
    ctx.lineage([SOURCE], [RAW])
    return StepOutcome(rows_in=n, rows_out=n, message=f"{len(new)} editions, {n} rows" if new else "no new edition")


def refine(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "slv_households", {"comment": f"Silver: checked estimates of the survey. {CREDIT}"})
    comment = f"The survey, typed, one row for each area, edition and part. {CREDIT}"
    tbl = ensure_table(ctx.catalog, ESTIMATES, SILVER_SCHEMA, properties={"comment": comment})
    con = duckdb.connect()
    con.register("raw", ctx.sql(f"SELECT * FROM {_t(RAW)}"))  # noqa: S608
    con.execute(f"CREATE TABLE estimates AS {sql.SILVER_SQL}")
    apart = [
        f"{year}: {usa:,.0f} people in the country, {states or 0:,.0f} in states, {counties or 0:,.0f} in counties"
        for year, years, usa, states, counties, n in con.sql(sql.FIT_SQL).fetchall()
        if usa != states or (years == 5 and (usa != counties or n < COUNTIES))
    ]
    large = sorted(what for (what,) in con.sql(sql.TOO_LARGE_SQL).fetchall())
    checks = [
        ctx.quality(ESTIMATES, "states and counties add up to the country", not apart, apart[:10], "none"),
        ctx.quality(ESTIMATES, "no part is larger than its whole", not large, large[:10], "none"),
    ]
    if not all(checks):
        raise DataQualityError(f"The survey does not fit together: {'; '.join([*apart, *large][:10])}")
    rows = _stamped(ctx, con.sql("SELECT * FROM estimates").to_arrow_table())
    tbl.overwrite(conform(rows, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([RAW], [ESTIMATES])
    return StepOutcome(rows_in=rows.num_rows, rows_out=rows.num_rows, message=f"{rows.num_rows} estimates")


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_households", {"comment": f"Gold: how Americans live. {CREDIT}"})
    con = duckdb.connect()
    con.register("estimates", ctx.sql(f"SELECT * FROM {_t(ESTIMATES)}"))  # noqa: S608
    con.execute("CREATE TABLE states (state_code VARCHAR, state VARCHAR)")
    con.executemany("INSERT INTO states VALUES (?, ?)", [(code, s[0]) for code, s in us_states.STATES.items()])
    con.execute(f"CREATE TABLE wide AS {sql.wide_sql(tuple(source.PARTS))}")
    ready = {area: con.sql(sql.gold_sql(area)).to_arrow_table() for area in GOLD}
    # Everything is checked before the first table changes.
    for area, data in ready.items():
        validate(ctx, GOLD[area], rules.contract(area), data)
    for area, data in ready.items():
        comment = f"{_COMMENTS[area]}. {CREDIT}"
        tbl = ensure_table(ctx.catalog, GOLD[area], _gold_schema(area), properties={"comment": comment})
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([ESTIMATES], list(GOLD.values()))
    now = ready["usa"].to_pylist()[-1]
    return StepOutcome(
        rows_in=con.sql("SELECT count(*) FROM wide").fetchall()[0][0],
        rows_out=sum(data.num_rows for data in ready.values()),
        snapshot_id=ctx.catalog.load_table(GOLD["state"]).current_snapshot().snapshot_id,
        message=f"Median rent in the USA in {now['year']}: {now['rent_usd']:,.0f} dollars a month",
    )


pipeline = Pipeline(
    name="households_medallion",
    title="How Americans live: Bronze → Silver → Gold",
    description="Loads the American Community Survey of the US Census Bureau: what people earn and pay for rent, how "
    "many are poor or out of work, what homes are worth, how people get to work, their schooling, health insurance and "
    "where they were born. For the country, each state, 650 cities and 520 metro areas in each year since 2021, and "
    "for every county.",
    domain="households",
    example="In which big city do tenants pay the most of their income for rent?",
    refresh=Refresh("20 10 * * 3"),
    headlines=(
        Headline("Median rent in the USA, dollars a month", GOLD["usa"], "rent_usd", "year"),
        Headline("People in the USA below the poverty line", GOLD["usa"], "poor_pct", "year", "%"),
    ),
    joins=(
        Join(GOLD["county"], "gld_us_counties.dim_county", "county_code"),
        *(Join(GOLD[area], "gld_us_banks.dim_state", "state_code") for area in ("state", "county", "city")),
    ),
    topics=(
        "rent",
        "rents",
        "tenants",
        "household income",
        "median income",
        "poverty",
        "poorest",
        "commute",
        "commuting",
        "work from home",
        "working from home",
        "health insurance",
        "uninsured",
        "immigrants",
        "born abroad",
        "live alone",
        "home owners",
        "bachelor's degree",
        "out of work",
    ),
    params=[
        Param(
            "first_year",
            "integer",
            source.FIRST_YEAR,
            "First edition to load, 2021 or later. Editions that did not change are not loaded again",
        )
    ],
    validate=lambda p: (first_year(p), None)[1],
    steps=[
        Step("ingest", "Download new editions", ingest, [SOURCE], [RAW]),
        Step("refine", "Give types, and compare the areas with the country", refine, [RAW], [ESTIMATES]),
        Step("build_gold", "Work out shares and changes", build_gold, [ESTIMATES], list(GOLD.values())),
    ],
)
