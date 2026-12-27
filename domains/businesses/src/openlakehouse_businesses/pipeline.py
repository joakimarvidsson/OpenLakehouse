"""Business pipeline: businesses, jobs and wages by industry in each county and state of the USA in each year since
2012 → Bronze → Silver → Gold (ADR-0210).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_business.patterns_raw``     rows of the files as delivered, as text, one partition for each area and year
* ``brz_business.names_raw``        the lists of industries and counties
* ``slv_business.patterns``         typed, with the level of each industry; secret numbers are empty
* ``gld_business.dim_industry``     sectors, groups and industries with their names
* ``gld_business.fct_county_year``, ``fct_state_year``, ``fct_usa_year``                all industries together
* ``gld_business.fct_county_sector_year``, ``fct_state_sector_year``, ``fct_usa_sector_year``        20 sectors
* ``gld_business.fct_county_industry_year``   groups of industries (four digits), which is what a county still tells
* ``gld_business.fct_state_industry_year``, ``fct_usa_industry_year``                   industries (six digits)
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
from pyiceberg.expressions import AlwaysTrue, And, EqualTo
from pyiceberg.partitioning import PartitionField, PartitionSpec
from pyiceberg.schema import Schema
from pyiceberg.transforms import IdentityTransform
from pyiceberg.types import DoubleType, IntegerType, LongType, NestedField, StringType, TimestamptzType

from . import rules, source
from . import transforms as sql

RAW, NAMES = "brz_business.patterns_raw", "brz_business.names_raw"
PATTERNS = "slv_business.patterns"
INDUSTRY = "gld_business.dim_industry"
COUNTY_YEAR, STATE_YEAR, USA_YEAR = (f"gld_business.fct_{area}_year" for area in source.AREAS)
COUNTY_SECTOR, STATE_SECTOR, USA_SECTOR = (f"gld_business.fct_{area}_sector_year" for area in source.AREAS)
COUNTY_INDUSTRY, STATE_INDUSTRY, USA_INDUSTRY = (f"gld_business.fct_{area}_industry_year" for area in source.AREAS)
SOURCE = "https://www.census.gov/programs-surveys/cbp.html"
CREDIT = "Source: US Census Bureau, County Business Patterns"
FITS = 0.0001  # the areas may differ by this share: the Bureau changes small numbers to keep them secret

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


def _by(*columns: str) -> PartitionSpec:
    """Partitions by the first columns of a table."""
    return PartitionSpec(
        *[
            PartitionField(source_id=i, field_id=999 + i, transform=IdentityTransform(), name=name)
            for i, name in enumerate(columns, 1)
        ]
    )


RAW_SCHEMA = _schema(
    [
        ("area", _TEXT, "county, state or usa"),
        ("year", _INT, "Year"),
        ("version", _TEXT, "Name of the file, and when the Bureau wrote it"),
        ("place", _TEXT, "Number of the county (five digits) or state (two), or US"),
        ("naics", _TEXT, "Industry as delivered, such as 3121//"),
        ("emp_nf", _TEXT, "How much the number of employees was changed: G little, H and J more. D and S: secret"),
        ("emp", _TEXT, "Employees in the week of March 12"),
        ("ap_nf", _TEXT, "The same for the payroll"),
        ("ap", _TEXT, "Payroll of the year, thousand USD"),
        ("est", _TEXT, "Establishments"),
        *_META,
    ]
)
NAMES_SCHEMA = _schema(
    [
        ("kind", _TEXT, "industry or county"),
        ("since", _INT, "First year that the list is for"),
        ("code", _TEXT, "Industry as delivered, or number of the county"),
        ("name", _TEXT, "Name"),
        *_META,
    ]
)
_FIGURES: list[Column] = [
    (
        "establishments",
        _INT,
        "Places of business with employees, such as shops, offices and plants. A company can have several",
    ),
    (
        "employees",
        _BIG,
        "Jobs on March 12. Without self-employed people, farm workers, railroads and most of the government. Empty: "
        "the Bureau keeps it secret, mostly before 2018",
    ),
    ("payroll_usd", _BIG, "Wages of the whole year before tax, US dollars. Empty: secret"),
]
_PAY: Column = ("pay_per_employee_usd", _NUM, "payroll_usd for each employee. Part-time jobs count as whole ones")
_JOBS_PCT: Column = ("jobs_pct", _NUM, "Share of all employees of the place, %")
_TIMES: Column = (
    "times_usa_share",
    _NUM,
    "What a place is known for: its jobs_pct divided by that of the whole country. 1 is the same as the country, 5 is "
    "five times as much. High with few employees too, so look at both",
)
_CHANGE: Column = (
    "employees_change_pct",
    _NUM,
    "Employees against the year before, %. Large where few people work: for the most employees order by employees",
)
SILVER_SCHEMA = _schema(
    [
        ("year", _INT, "Year"),
        ("area", _TEXT, "county, state or usa. Do not add them up"),
        ("place", _TEXT, "Number of the county or state, or US. A county 999 is the whole state"),
        ("level", _TEXT, "total, sector, group or industry. Do not add them up"),
        ("industry_code", _TEXT, "Sector, group or industry. Empty for the total"),
        ("sector_code", _TEXT, "Sector of the industry"),
        *_FIGURES,
        *_META,
    ]
)

_YEAR: Column = ("year", _INT, "Year")
_COUNTY: list[Column] = [
    (
        "county_code",
        _TEXT,
        "Number of the county (FIPS), five digits. Connecticut has regions since 2022. Joins to dim_county",
    ),
    _YEAR,
]
_COUNTY_NAME: list[Column] = [
    ("county", _TEXT, "County and state, such as Cook, Illinois"),
    ("state_code", _TEXT, "State such as TX, or DC. Joins to dim_state"),
]
_STATE: list[Column] = [("state_code", _TEXT, "State such as TX, or DC. Joins to dim_state"), _YEAR]
_SECTOR: Column = ("sector", _TEXT, "Name of the sector, such as Construction")
_SECTOR_KEY: Column = ("sector_code", _TEXT, "Sector (NAICS), such as 31-33. Joins to dim_industry on industry_code")
_SECTOR_OF: list[Column] = [("sector_code", _TEXT, "Sector (NAICS), such as 31-33"), _SECTOR]
_GROUP_KEY: Column = (
    "industry_code",
    _TEXT,
    "Group of industries (NAICS), four digits, such as 7225. Joins to dim_industry",
)
_CODE_KEY: Column = ("industry_code", _TEXT, "Industry (NAICS), six digits, such as 312120. Joins to dim_industry")
_NAME: Column = ("industry", _TEXT, "Name, such as Breweries")
_GROUP_OF: list[Column] = [
    ("group_code", _TEXT, "Its group, four digits"),
    ("industry_group", _TEXT, "Name of the group"),
]
_LARGEST: list[Column] = [
    ("largest_sector", _TEXT, "Sector with the most employees that are known"),
    ("largest_sector_pct", _NUM, "Its share of all employees, %"),
]
_SMALL = "Since 2017 an industry with one or two establishments in a place is not told"
_ALL = "All industries together, one row for each"
# Table: columns, how many of them are the key, comment, contract
GOLD: dict[str, tuple[Schema, str, Any]] = {
    ident: (_schema(columns, key), f"{comment}. {CREDIT}", contract)
    for ident, columns, key, comment, contract in (
        (
            INDUSTRY,
            [
                ("industry_code", _TEXT, "Number (NAICS): 31-33 is a sector, 3121 a group in it, 312120 an industry"),
                _NAME,
                ("level", _TEXT, "sector, group or industry"),
                *_SECTOR_OF,
                *_GROUP_OF,
            ],
            1,
            "Industries of North America with their groups and sectors",
            rules.INDUSTRY,
        ),
        (
            COUNTY_YEAR,
            [*_COUNTY, *_COUNTY_NAME, *_FIGURES, _PAY, *_LARGEST, _CHANGE],
            2,
            f"Businesses, employees and wages of each US county in each year. {_ALL} county and year",
            rules.COUNTY_YEAR,
        ),
        (
            COUNTY_SECTOR,
            [*_COUNTY, _SECTOR_KEY, *_COUNTY_NAME, _SECTOR, *_FIGURES, _PAY, _JOBS_PCT, _TIMES],
            3,
            f"Businesses, employees and wages of each US county by sector (20) in each year. {_SMALL}",
            rules.COUNTY_SECTOR,
        ),
        (
            COUNTY_INDUSTRY,
            [*_COUNTY, _GROUP_KEY, *_COUNTY_NAME, _NAME, *_SECTOR_OF, *_FIGURES, _PAY, _JOBS_PCT, _TIMES],
            3,
            "Businesses, employees and wages of each US county by group of industries (about 290, such as restaurants) "
            f"in each year. For what a county is known for. {_SMALL}",
            rules.COUNTY_INDUSTRY,
        ),
        (
            STATE_YEAR,
            [*_STATE, *_FIGURES, _PAY, *_LARGEST, _CHANGE],
            2,
            f"Businesses, employees and wages of each US state in each year. {_ALL} state and year",
            rules.STATE_YEAR,
        ),
        (
            STATE_SECTOR,
            [*_STATE, _SECTOR_KEY, _SECTOR, *_FIGURES, _PAY, _JOBS_PCT, _TIMES],
            3,
            "Businesses, employees and wages of each US state by sector (20) in each year",
            rules.STATE_SECTOR,
        ),
        (
            STATE_INDUSTRY,
            [*_STATE, _CODE_KEY, _NAME, *_GROUP_OF, *_SECTOR_OF, *_FIGURES, _PAY, _JOBS_PCT, _TIMES],
            3,
            "Businesses, employees and wages of each US state by industry (about 970, such as breweries) in each "
            f"year. {_SMALL}",
            rules.STATE_INDUSTRY,
        ),
        (
            USA_YEAR,
            [_YEAR, *_FIGURES, _PAY, _CHANGE],
            1,
            f"Businesses, employees and wages of the USA in each year. {_ALL} year",
            rules.USA_YEAR,
        ),
        (
            USA_SECTOR,
            [_YEAR, _SECTOR_KEY, _SECTOR, *_FIGURES, _PAY, _JOBS_PCT],
            2,
            "Businesses, employees and wages of the USA by sector (20) in each year",
            rules.USA_SECTOR,
        ),
        (
            USA_INDUSTRY,
            [_YEAR, _CODE_KEY, _NAME, *_GROUP_OF, *_SECTOR_OF, *_FIGURES, _PAY, _JOBS_PCT],
            2,
            "Businesses, employees and wages of the USA by industry (about 970, such as breweries) in each year",
            rules.USA_INDUSTRY,
        ),
    )
}


# ---------------------------------------------------------------------------------------------- helpers
def first_year(params: dict[str, Any], today: dt.date | None = None) -> int:
    first = int(params.get("first_year") or source.FIRST_YEAR)
    last = (today or dt.datetime.now(dt.UTC).date()).year - 4  # a year is told after a year and a half
    if not source.FIRST_YEAR <= first <= last:
        raise ValueError(f"first_year must be a year from {source.FIRST_YEAR} to {last}")
    return first


def _years(ctx: StepContext) -> list[int]:
    rows = ctx.sql(f"SELECT DISTINCT year FROM {_t(PATTERNS)} ORDER BY 1")  # noqa: S608
    return [r["year"] for r in rows.to_pylist()]


def _rebuild(ctx: StepContext, tbl: Any, parts: Iterable[pa.Table]) -> int:
    """Replace the whole table in one commit, a part at a time: people see the old rows or the new ones, never a mix."""
    rows = 0
    done = {"olh.run_id": ctx.run_id}
    with tbl.transaction() as tx:
        if tbl.current_snapshot():
            tx.delete(AlwaysTrue(), snapshot_properties=done)
        for data in parts:
            tx.append(conform(data, tbl), snapshot_properties=done)
            rows += data.num_rows
    return rows


def _stamped(ctx: StepContext, rows: pa.Table, **values: Any) -> pa.Table:
    now = pa.scalar(dt.datetime.now(dt.UTC), pa.timestamp("us", tz="UTC"))
    for name, value in (values | {"_batch_id": ctx.run_id, "_ingested_at": now}).items():
        rows = rows.append_column(name, pa.repeat(value, rows.num_rows))
    return rows


# ---------------------------------------------------------------------------------------------- steps
def ingest(ctx: StepContext, transport: Any = None, wait_s: float = 1.0) -> StepOutcome:
    first = first_year(ctx.params)
    ensure_namespace(ctx.catalog, "brz_business", {"comment": f"Bronze: US businesses as delivered. {CREDIT}"})
    comment = f"As delivered, without the levels of industries that are not used. {CREDIT}"
    tbl = ensure_table(ctx.catalog, RAW, RAW_SCHEMA, _by("area", "year"), properties={"comment": comment})
    names = ensure_table(ctx.catalog, NAMES, NAMES_SCHEMA, properties={"comment": f"As delivered. {CREDIT}"})
    known = {
        (r["area"], r["year"]): r["version"]
        for r in ctx.sql(f"SELECT DISTINCT area, year, version FROM {_t(RAW)}").to_pylist()  # noqa: S608
    }
    url, loaded = get_settings().business_url.rstrip("/"), 0
    with source.client(transport) as http:
        for file in source.files(http, url, first, wait_s):
            if known.get((file.area, file.year)) == file.version:
                continue
            rows = source.load(http, url, file, wait_s)
            rows = _stamped(ctx, rows, area=file.area, year=pa.scalar(file.year, pa.int32()), version=file.version)
            tbl.overwrite(
                conform(rows, tbl),
                overwrite_filter=And(EqualTo("area", file.area), EqualTo("year", file.year)),
                snapshot_properties={"olh.run_id": ctx.run_id},
            )
            loaded += rows.num_rows
            ctx.log(f"{file.version}: {rows.num_rows} rows")
        lists = _stamped(ctx, pa.Table.from_pylist(source.names(http, url, wait_s)))
    names.overwrite(conform(lists, names), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SOURCE], [RAW, NAMES])
    return StepOutcome(rows_in=loaded, rows_out=loaded, message=f"{loaded} rows" if loaded else "no file has changed")


def refine(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "slv_business", {"comment": f"Silver: checked US businesses. {CREDIT}"})
    tbl = ensure_table(
        ctx.catalog,
        PATTERNS,
        SILVER_SCHEMA,
        _by("year"),
        properties={"comment": f"Businesses by place and industry, typed. {CREDIT}"},
    )
    years = [r["year"] for r in ctx.sql(f"SELECT DISTINCT year FROM {_t(RAW)} ORDER BY 1").to_pylist()]  # noqa: S608
    apart: list[str] = []

    def typed() -> Iterable[pa.Table]:
        for year in years:
            con = duckdb.connect()
            con.register("raw", ctx.sql(f"SELECT * FROM {_t(RAW)} WHERE year = {year}"))  # noqa: S608
            con.execute(f"CREATE TABLE patterns AS {sql.SILVER_SQL}")
            ((_, counties, states, usa, state_jobs, usa_jobs),) = con.sql(
                sql.FIT_SQL.format(table="patterns")
            ).fetchall()
            if (
                max(abs((counties or 0) - usa), abs((states or 0) - usa)) > FITS * usa
                or abs(state_jobs - usa_jobs) > FITS * usa_jobs
            ):
                apart.append(f"{year}: {counties} in counties, {states} in states, {usa} in the country")
            yield _stamped(ctx, con.sql("SELECT * FROM patterns").to_arrow_table())
        # The commit is not made if this stops.
        if not ctx.quality(PATTERNS, "counties and states add up to the country", not apart, apart, "none"):
            raise DataQualityError(f"The places do not add up to the country: {'; '.join(apart)}")

    rows = _rebuild(ctx, tbl, typed())
    ctx.lineage([RAW], [PATTERNS])
    return StepOutcome(rows_in=rows, rows_out=rows, message=f"{rows} rows of {len(years)} years")


def _names(ctx: StepContext) -> duckdb.DuckDBPyConnection:
    """A database with the names of industries, counties and states."""
    con = duckdb.connect()
    con.register("names", ctx.sql(f"SELECT * FROM {_t(NAMES)}"))  # noqa: S608
    fips = [{"fips": n, "state_code": code, "state": STATES[code][0]} for n, code in sql.STATE_OF.items()]
    con.register("states", pa.Table.from_pylist(fips))
    con.execute(f"CREATE TABLE named AS {sql.NAMES_SQL}")
    con.execute(f"CREATE TABLE industries AS {sql.INDUSTRY_SQL}")
    con.execute(
        "CREATE TABLE places AS SELECT county_code AS place, county_code, county, state_code "  # noqa: S608
        f"FROM ({sql.COUNTY_SQL}) WHERE right(county_code, 3) <> '{sql.NOWHERE}' "
        "UNION ALL SELECT fips, NULL, NULL, state_code FROM states"
    )
    return con


def _year(ctx: StepContext, con: duckdb.DuckDBPyConnection, year: int) -> None:
    con.execute("DROP TABLE IF EXISTS patterns")
    con.register("of_year", ctx.sql(f"SELECT * FROM {_t(PATTERNS)} WHERE year = {year}"))  # noqa: S608
    con.execute("CREATE TABLE patterns AS SELECT * EXCLUDE (_batch_id, _ingested_at) FROM of_year")
    con.unregister("of_year")
    con.execute(f"CREATE OR REPLACE TABLE usa AS {sql.USA_SQL}")


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_business", {"comment": f"Gold: businesses and jobs of the USA. {CREDIT}"})
    con, years = _names(ctx), _years(ctx)
    ((places, industries),) = (
        ctx.sql(
            "SELECT list(DISTINCT place) FILTER (area <> 'usa'), "  # noqa: S608
            f"list(DISTINCT industry_code) FILTER (level <> 'total') FROM {_t(PATTERNS)}"
        )
        .to_pandas()
        .itertuples(index=False)
    )
    named = {p for (p,) in con.sql("SELECT place FROM places").fetchall()}
    unnamed = sorted(p for p in places if p not in named and not p.endswith(sql.NOWHERE))
    named = {i for (i,) in con.sql("SELECT industry_code FROM industries").fetchall()}
    unnamed += sorted(i for i in industries if i not in named)
    if not ctx.quality(PATTERNS, "each county and industry has a name", not unnamed, unnamed[:10], "none"):
        raise DataQualityError(f"The lists of the Bureau have no name for {', '.join(unnamed[:10])}")
    by_year = {
        COUNTY_YEAR: sql.totals("county"),
        COUNTY_SECTOR: sql.by_industry("county", "sector"),
        STATE_YEAR: sql.totals("state"),
        STATE_SECTOR: sql.by_industry("state", "sector"),
        STATE_INDUSTRY: sql.by_industry("state", "industry"),
        USA_SECTOR: sql.usa("sector"),
        USA_INDUSTRY: sql.usa("industry"),
    }
    parts: dict[str, list[pa.Table]] = {ident: [] for ident in by_year}
    for year in years:
        _year(ctx, con, year)
        for ident, query in by_year.items():
            parts[ident].append(con.sql(query).to_arrow_table())
    ready = {ident: pa.concat_tables(tables) for ident, tables in parts.items()}
    for ident, key in ((COUNTY_YEAR, "county_code"), (STATE_YEAR, "state_code")):
        con.register("yearly", ready[ident])
        ready[ident] = con.sql(sql.CHANGE_SQL.format(table="yearly", key=key)).to_arrow_table()
    ready[INDUSTRY] = con.sql("SELECT * FROM industries ORDER BY 1").to_arrow_table()
    con.execute("DROP TABLE patterns")
    totals = ctx.sql(f"SELECT * FROM {_t(PATTERNS)} WHERE area = 'usa' AND level = 'total'")  # noqa: S608
    con.register("patterns", totals)
    ready[USA_YEAR] = con.sql(sql.USA_YEAR_SQL).to_arrow_table()
    con.unregister("patterns")
    tables = {
        ident: ensure_table(ctx.catalog, ident, schema, properties={"comment": comment})
        for ident, (schema, comment, _) in GOLD.items()
    }
    for ident, data in ready.items():
        validate(ctx, ident, GOLD[ident][2], data)

    def groups() -> Iterable[pa.Table]:
        for year in years:
            _year(ctx, con, year)
            data = con.sql(sql.by_industry("county", "group")).to_arrow_table()
            validate(ctx, COUNTY_INDUSTRY, rules.COUNTY_INDUSTRY, data)
            yield data

    # Everything is checked before the first table changes.
    total = _rebuild(ctx, tables[COUNTY_INDUSTRY], groups())
    for ident, data in ready.items():
        tables[ident].overwrite(conform(data, tables[ident]), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([PATTERNS, NAMES], list(GOLD))
    return StepOutcome(
        rows_in=total,
        rows_out=total + sum(data.num_rows for data in ready.values()),
        snapshot_id=ctx.catalog.load_table(COUNTY_INDUSTRY).current_snapshot().snapshot_id,
        message=f"{len(set(ready[COUNTY_YEAR]['county_code'].to_pylist()))} counties and {ready[INDUSTRY].num_rows} "
        f"industries, {years[0]} to {years[-1]}",
    )


_COUNTY_DIM, _STATE_DIM = "gld_us_counties.dim_county", "gld_us_banks.dim_state"
pipeline = Pipeline(
    name="businesses_medallion",
    title="US businesses and jobs by industry: Bronze → Silver → Gold",
    description="Loads how many businesses, employees and wages each industry has in each of the 3,100 counties and 51 "
    "states of the USA in each year since 2012, from the County Business Patterns of the US Census Bureau. Builds the "
    "share of each industry, what a place is known for against the country, pay for each employee and the change of a "
    "year in Gold.",
    domain="businesses",
    example="What industries is Clark, Nevada known for?",
    refresh=Refresh("0 9 * * 5"),
    headlines=(
        Headline("Employees of businesses in the USA, change in a year", USA_YEAR, "employees_change_pct", "year"),
    ),
    joins=(
        *(Join(fact, _COUNTY_DIM, "county_code") for fact in (COUNTY_YEAR, COUNTY_SECTOR, COUNTY_INDUSTRY)),
        *(Join(fact, _STATE_DIM, "state_code") for fact in (STATE_YEAR, STATE_SECTOR, STATE_INDUSTRY)),
        *(Join(fact, INDUSTRY, "industry_code") for fact in (COUNTY_INDUSTRY, STATE_INDUSTRY, USA_INDUSTRY)),
        *(Join(fact, INDUSTRY, "sector_code", "industry_code") for fact in (COUNTY_SECTOR, STATE_SECTOR, USA_SECTOR)),
    ),
    topics=(
        "businesses by county",
        "business patterns",
        "jobs by industry",
        "jobs by county",
        "industries of a county",
        "industry in the county",
        "industries",
        "naics",
        "establishments",
        "number of businesses",
        "how many breweries",
        "breweries",
        "restaurants",
        "employees by industry",
        "wages by industry",
        "wages by county",
        "payroll",
        "largest industry",
        "sector employs",
        "known for",
    ),
    params=[
        Param(
            "first_year",
            "integer",
            source.FIRST_YEAR,
            "First year to load, 2012 or later. Files that did not change are not loaded again",
        )
    ],
    validate=lambda p: (first_year(p), None)[1],
    steps=[
        Step("ingest", "Download the files that changed", ingest, [SOURCE], [RAW, NAMES]),
        Step(
            "refine",
            "Give types and levels, and compare counties and states with the country",
            refine,
            [RAW],
            [PATTERNS],
        ),
        Step(
            "build_gold",
            "Add names, shares, pay and what a place is known for",
            build_gold,
            [PATTERNS, NAMES],
            list(GOLD),
        ),
    ],
)
