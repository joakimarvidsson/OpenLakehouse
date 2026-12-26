"""US counties medallion pipeline: people, income, output and house prices → Bronze → Silver → Gold (ADR-0162).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_us_counties.figures_raw``   every figure as delivered, as text, one set for each edition of a source
* ``slv_us_counties.observations``  one checked value for each measure, place and year
* ``slv_us_counties.places``        the counties with their name and state
* ``slv_us_counties.rejects``       figures that were set aside, with the reason
* ``gld_us_counties.dim_county``    location dimension: county, state, region, division
* ``gld_us_counties.fct_county_year`` people, income, output and house prices of each county and year since 1969
* ``gld_us_counties.fct_state_year`` the same of each state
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
from openlakehouse.pipelines.us_states import STATES
from openlakehouse.quality import validate
from pyiceberg.schema import Schema
from pyiceberg.types import BooleanType, DoubleType, IntegerType, LongType, NestedField, StringType, TimestamptzType

from . import source
from .places import COMBINED_OF, PARTS, STATE_OF
from .rules import COUNTY_CONTRACT, SILVER_CONTRACT, STATE_CONTRACT, YEAR_CONTRACT
from .transforms import CHECKS_SQL, COUNTY_SQL, DIM_COUNTY_SQL, PLACES_SQL, SILVER_SQL, STATE_SQL, WIDE_SQL

BRONZE = "brz_us_counties.figures_raw"
SILVER = "slv_us_counties.observations"
PLACES = "slv_us_counties.places"
REJECTS = "slv_us_counties.rejects"
DIM_COUNTY = "gld_us_counties.dim_county"
COUNTY_YEAR = "gld_us_counties.fct_county_year"
STATE_YEAR = "gld_us_counties.fct_state_year"
SOURCES = {
    "bea_income": "https://apps.bea.gov/regional/downloadzip.htm",
    "bea_gdp": "https://apps.bea.gov/regional/downloadzip.htm",
    "census": "https://www.census.gov/programs-surveys/popest.html",
    "fhfa": "https://www.fhfa.gov/data/hpi",
}
CREDIT = "Sources: U.S. Bureau of Economic Analysis, U.S. Census Bureau, Federal Housing Finance Agency"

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
        ("source", StringType(), "bea_income, bea_gdp, census or fhfa"),
        ("edition", StringType(), "Digest of the file"),
        *((c, StringType(), "As delivered") for c in source.COLUMNS),
        *_META,
    ]
)
SILVER_SCHEMA = _schema(
    [
        ("measure", StringType(), "What was measured, such as population or income_thousand_usd. Never mix them"),
        ("place_code", StringType(), "Number of the county or state (FIPS), 00000 for the country"),
        ("year", IntegerType(), "Year"),
        ("level", StringType(), "country, state or county. Never add them up together"),
        ("value", DoubleType(), "The figure"),
        ("source", StringType(), "bea_income, bea_gdp, census or fhfa"),
        *_META,
    ],
    key=3,
)
_COUNTY: Column = ("county_code", StringType(), "Number of the county of five digits (FIPS), such as 48201")
_STATE: Column = ("state_code", StringType(), "State of two letters, such as TX")
PLACES_SCHEMA = _schema([_COUNTY, ("county_name", StringType(), "Name"), _STATE, *_META], key=1)
REJECTS_SCHEMA = _schema(
    [
        ("source", StringType(), "Where it is from"),
        ("measure", StringType(), "What was measured"),
        ("place_code", StringType(), "Place as delivered"),
        ("place_name", StringType(), "Place as delivered"),
        ("year", StringType(), "Year as delivered"),
        ("value", StringType(), "Figure as delivered"),
        ("reason", StringType(), "Why it was set aside"),
        *_META,
    ]
)
_YEAR: Column = ("year", IntegerType(), "Year. Income and output end a year before the newest population at times")
_FIGURES: list[Column] = [
    ("population", LongType(), "People on 1 July"),
    ("population_change_pct", DoubleType(), "People compared with a year before, %"),
    ("births", LongType(), "Births in the twelve months to 1 July. Since 2021"),
    ("deaths", LongType(), "Deaths in the twelve months to 1 July. Since 2021"),
    ("moved_from_abroad", LongType(), "People who came from abroad less those who left. Since 2021"),
    ("moved_within_usa", LongType(), "People who came from the rest of the USA less those who left. Since 2021"),
    ("income_usd", DoubleType(), "Income of all people before taxes, in dollars of that year. Can be added up"),
    ("income_per_person_usd", DoubleType(), "Income per person, in dollars of that year. Never add up or average"),
    (
        "income_vs_usa_pct",
        DoubleType(),
        "Income per person compared with the whole USA: 100 is the same, 120 is 20% more",
    ),
    ("gdp_usd", DoubleType(), "Output of the economy (GDP) in dollars of that year. Since 2001. Can be added up"),
    ("gdp_per_person_usd", DoubleType(), "GDP for each person who lives there, in dollars of that year"),
    ("real_gdp_change_pct", DoubleType(), "GDP without inflation compared with a year before, %"),
]
GOLD: dict[str, tuple[Schema, str]] = {
    DIM_COUNTY: (
        _schema(
            [
                _COUNTY,
                ("place", StringType(), "Name with its state, such as Harris, Texas"),
                ("county_name", StringType(), "Name alone. Many states have a county of the same name"),
                (
                    "kind",
                    StringType(),
                    "county, combined (a county of Virginia or Hawaii with the small cities in it) or part (one of "
                    "those, whose figures are under its area_code)",
                ),
                ("area_code", StringType(), "county_code of the area with its figures. The same, except for a part"),
                _STATE,
                ("state", StringType(), "Name of the state"),
                ("region", StringType(), "Northeast, Midwest, South or West"),
                ("division", StringType(), "One of the nine divisions of the Census Bureau, such as Pacific"),
                ("is_current", BooleanType(), "false: a county that no longer exists, such as those of Connecticut"),
                ("population", LongType(), "Newest number of people. For a part, that of its area"),
                ("first_year", IntegerType(), "First year with figures"),
                ("last_year", IntegerType(), "Newest year with figures"),
            ],
            key=1,
        ),
        "US counties with their state and region. Join on county_code. To join other tables by county (FIPS), use "
        f"county_code here and then area_code for the figures. {CREDIT}",
    ),
    COUNTY_YEAR: (
        _schema(
            [
                _COUNTY,
                _YEAR,
                _STATE,
                *_FIGURES,
                ("house_price_index", DoubleType(), "House prices, 2000 = 100 for every county. No dollars"),
                ("house_price_change_pct", DoubleType(), "House prices compared with a year before, %"),
                ("house_price_change_5y_pct", DoubleType(), "House prices compared with five years before, %"),
            ],
            key=2,
        ),
        "People, income, output and house prices of each US county and year since 1969. Join dim_county on county_code "
        f"for its name. Counties of a year add up to the country. {CREDIT}; changes and shares are calculated here",
    ),
    STATE_YEAR: (
        _schema([_STATE, _YEAR, *_FIGURES], key=2),
        "People, income and output of each US state and year since 1969, as the agencies have them. "
        f"{CREDIT}; changes and shares are calculated here",
    ),
}


def _t(ident: str) -> str:
    return f"lakehouse.{ident}"


# ---------------------------------------------------------------------------------------------- steps
def ingest(ctx: StepContext, wait_s: float = 1.0) -> StepOutcome:
    ensure_namespace(ctx.catalog, "brz_us_counties", {"comment": f"Bronze: US counties as delivered. {CREDIT}"})
    tbl = ensure_table(ctx.catalog, BRONZE, BRONZE_SCHEMA, properties={"comment": f"As delivered. {CREDIT}"})
    loaded = {
        r["source"]: r["edition"]
        for r in ctx.sql(
            f"SELECT source, arg_max(edition, _ingested_at) AS edition FROM {_t(BRONZE)} GROUP BY 1"  # noqa: S608
        ).to_pylist()
    }
    cfg, today = get_settings(), dt.datetime.now(dt.UTC)
    bea = cfg.bea_url.rstrip("/")
    with source.client() as http:
        editions = {
            "bea_income": source.fetch_bea(http, bea, "CAINC1", wait_s),
            "bea_gdp": source.fetch_bea(http, bea, "CAGDP1", wait_s),
            "census": source.fetch_people(http, cfg.census_url.rstrip("/"), today.year, wait_s),
            "fhfa": source.fetch_prices(http, cfg.fhfa_counties_url.rstrip("/"), wait_s),
        }
    new = {name: e for name, e in editions.items() if loaded.get(name) != e.digest}
    ctx.log(f"New editions: {', '.join(new) or 'none'}")
    now = pa.scalar(today, pa.timestamp("us", tz="UTC"))
    batches = []
    for name, e in new.items():
        rows = e.rows
        for column, value in (
            ("source", name),
            ("edition", e.digest),
            ("_batch_id", ctx.run_id),
            ("_ingested_at", now),
        ):
            rows = rows.append_column(column, pa.repeat(value, e.rows.num_rows))
        batches.append(conform(rows, tbl))
    n = sum(b.num_rows for b in batches)
    if batches:
        # One commit, so that figures of different days never stand side by side after a failure in between
        tbl.append(pa.concat_tables(batches), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage(sorted(set(SOURCES.values())), [BRONZE])
    return StepOutcome(rows_in=n, rows_out=n, message=f"{n} figures, {len(new)} of {len(editions)} files are new")


def _connect() -> duckdb.DuckDBPyConnection:
    """DuckDB with the states and the combined counties."""
    con = duckdb.connect()
    states = [STATES[code] for code in STATE_OF.values()]
    con.register(
        "states",
        pa.table(
            {
                "number": list(STATE_OF),
                "state_code": list(STATE_OF.values()),
                "state": [s[0] for s in states],
                "region": [s[1] for s in states],
                "division": [s[2] for s in states],
            }
        ),
    )
    con.register(
        "parts",
        pa.table(
            {
                "part": list(COMBINED_OF),
                "whole": list(COMBINED_OF.values()),
                "is_largest": [PARTS[whole][0] == part for part, whole in COMBINED_OF.items()],
            }
        ),
    )
    return con


def refine(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "slv_us_counties", {"comment": f"Silver: checked figures of counties. {CREDIT}"})
    tbl = ensure_table(ctx.catalog, SILVER, SILVER_SCHEMA, properties={"comment": f"Checked figures. {CREDIT}"})
    places = ensure_table(ctx.catalog, PLACES, PLACES_SCHEMA, properties={"comment": f"US counties. {CREDIT}"})
    rejects = ensure_table(
        ctx.catalog, REJECTS, REJECTS_SCHEMA, properties={"comment": "Figures of the newest files that were set aside"}
    )
    con = _connect()
    con.register(
        "batch",
        ctx.sql(
            f"SELECT * FROM {_t(BRONZE)} WHERE (source, _ingested_at) IN "  # noqa: S608
            f"(SELECT (source, max(_ingested_at)) FROM {_t(BRONZE)} GROUP BY source)"
        ),
    )
    con.execute(f"CREATE TABLE sorted AS {SILVER_SQL}")
    good = con.sql(
        "SELECT measure, place_code, year, level, value, source, _batch_id, _ingested_at "
        "FROM sorted WHERE reason IS NULL ORDER BY 1, 2, 3"
    ).to_arrow_table()
    bad = con.sql(
        "SELECT source, measure, place_code, place_name, raw_year AS year, raw_value AS value, reason, _batch_id, "
        "_ingested_at FROM sorted WHERE reason IS NOT NULL ORDER BY 1, 2, 3, 5"
    ).to_arrow_table()
    n = good.num_rows + bad.num_rows
    before = ctx.sql(f"SELECT count(*) AS n FROM {_t(SILVER)}").to_pylist()[0]["n"]
    checks = [
        ctx.quality(SILVER, "less than 1% of the figures set aside", bad.num_rows < 0.01 * n, bad.num_rows, f"of {n}"),
        ctx.quality(SILVER, "no figures got lost", good.num_rows >= 0.95 * before, good.num_rows, f"about {before}"),
    ]
    if not all(checks):
        raise DataQualityError(f"{bad.num_rows} of {n} figures broke a rule, and {before} were there before")
    if bad.num_rows:
        ctx.log(f"Set {bad.num_rows} figures aside in {REJECTS}", "WARN")
    validate(ctx, SILVER, SILVER_CONTRACT, good)
    for table, data in (
        (rejects, bad),
        (places, con.sql(f"{PLACES_SQL} ORDER BY 1").to_arrow_table()),
        (tbl, good),
    ):
        table.overwrite(conform(data, table), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([BRONZE], [SILVER, PLACES, REJECTS])
    return StepOutcome(rows_in=n, rows_out=good.num_rows, message=f"{good.num_rows} figures, {bad.num_rows} set aside")


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_us_counties", {"comment": f"Gold: US counties. {CREDIT}"})
    con = _connect()
    con.register("observations", ctx.sql(f"SELECT * FROM {_t(SILVER)}"))
    con.register("places", ctx.sql(f"SELECT * FROM {_t(PLACES)}"))
    con.execute(f"CREATE TABLE wide AS {WIDE_SQL}")
    con.execute(f"CREATE TABLE counties AS {COUNTY_SQL}")
    con.execute(f"CREATE TABLE states_by_year AS {STATE_SQL}")
    built = {
        DIM_COUNTY: con.sql(f"{DIM_COUNTY_SQL} ORDER BY 1").to_arrow_table(),
        COUNTY_YEAR: con.sql("SELECT * FROM counties ORDER BY 1, 2").to_arrow_table(),
        STATE_YEAR: con.sql("SELECT * FROM states_by_year ORDER BY 1, 2").to_arrow_table(),
    }
    ((compared, off, country_off, newest, states),) = con.execute(CHECKS_SQL).fetchall()
    checks = [
        ctx.quality(
            COUNTY_YEAR,
            "the counties add up to their state",
            compared > 0 and off <= 0.01 * compared,
            f"{off} of {compared} years of a state do not",
            "at most 1%",
        ),
        ctx.quality(STATE_YEAR, "the states add up to the country", country_off == 0, country_off, 0),
        ctx.quality(COUNTY_YEAR, "the newest year has every county", newest >= 3000, newest, "at least 3000"),
        ctx.quality(STATE_YEAR, "the newest year has every state", states == len(STATES), states, len(STATES)),
    ]
    if not all(checks):
        raise DataQualityError("the figures of the counties, the states and the country do not fit together")
    validate(ctx, DIM_COUNTY, COUNTY_CONTRACT, built[DIM_COUNTY])
    validate(ctx, COUNTY_YEAR, YEAR_CONTRACT, built[COUNTY_YEAR])
    validate(ctx, STATE_YEAR, STATE_CONTRACT, built[STATE_YEAR])
    # Only after every check: a run that fails leaves Gold as it was. The dimension goes first, so that no fact is
    # without its county in between.
    for ident, data in built.items():
        schema, comment = GOLD[ident]
        tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": comment})
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SILVER, PLACES], list(built))
    ((figures,),) = con.execute("SELECT count(*) FROM observations").fetchall()
    return StepOutcome(
        rows_in=figures,
        rows_out=built[COUNTY_YEAR].num_rows + built[STATE_YEAR].num_rows,
        snapshot_id=ctx.catalog.load_table(COUNTY_YEAR).current_snapshot().snapshot_id,
        message=f"{newest} counties, {built[COUNTY_YEAR].num_rows} years of a county",
    )


pipeline = Pipeline(
    name="us_counties_medallion",
    title="US counties: Bronze → Silver → Gold",
    description="Loads the people, the income, the output and the house prices of every US county since 1969 from the "
    "Bureau of Economic Analysis, the Census Bureau and the Federal Housing Finance Agency, and builds a location "
    "dimension of counties, yearly changes and a comparison with the whole country in Gold.",
    domain="counties",
    example="Which counties of Texas gained the most people last year?",
    refresh=Refresh("10 8 * * 3"),
    joins=(
        Join(COUNTY_YEAR, DIM_COUNTY, "county_code"),
        Join(DIM_COUNTY, "gld_us_banks.dim_state", "state_code"),
        Join(STATE_YEAR, "gld_us_banks.dim_state", "state_code"),
    ),
    topics=(
        "county",
        "counties",
        "population of",
        "people live",
        "moved to",
        "moving to",
        "income per person",
        "personal income",
        "richest state",
        "poorest state",
        "gdp of texas",
        "gdp of california",
    ),
    steps=[
        Step(
            "ingest",
            "Download the four files and append those that are new",
            ingest,
            sorted(set(SOURCES.values())),
            [BRONZE],
        ),
        Step("refine", "Check each figure, set bad ones aside", refine, [BRONZE], [SILVER, PLACES, REJECTS]),
        Step(
            "build_gold",
            "Build the counties, their years and those of the states",
            build_gold,
            [SILVER, PLACES],
            [DIM_COUNTY, COUNTY_YEAR, STATE_YEAR],
        ),
    ],
)
