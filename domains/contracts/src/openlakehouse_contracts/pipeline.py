"""Contracts medallion pipeline: what the US government buys, from USAspending.gov → Bronze → Silver → Gold (ADR-0153).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_contracts.sums_raw``       sums as delivered, as text: by month, agency, industry, place and company
* ``slv_contracts.observations``   one checked sum for each fiscal year and code
* ``slv_contracts.rejects``        rows that were set aside, with the reason
* ``gld_contracts.dim_place``      location dimension: states, territories and countries where the work is done
* ``gld_contracts.dim_agency``, ``dim_industry``, ``dim_company``
* ``gld_contracts.fct_place_year``, ``fct_agency_year``, ``fct_industry_year``, ``fct_company_year``
* ``gld_contracts.fct_month``      all contracts by month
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
    Param,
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
    IntegerType,
    LongType,
    NestedField,
    StringType,
    TimestamptzType,
)

from . import transforms as sql
from .rules import PLACE_CONTRACT, SILVER_CONTRACT, fact
from .sectors import SECTORS, TERRITORIES
from .source import FIRST_YEAR, Row, Site, fiscal_year

BRONZE = "brz_contracts.sums_raw"
SILVER = "slv_contracts.observations"
REJECTS = "slv_contracts.rejects"
DIM_PLACE, PLACE = "gld_contracts.dim_place", "gld_contracts.fct_place_year"
DIM_AGENCY, AGENCY = "gld_contracts.dim_agency", "gld_contracts.fct_agency_year"
DIM_INDUSTRY, INDUSTRY = "gld_contracts.dim_industry", "gld_contracts.fct_industry_year"
DIM_COMPANY, COMPANY = "gld_contracts.dim_company", "gld_contracts.fct_company_year"
MONTH = "gld_contracts.fct_month"
SOURCE = "https://api.usaspending.gov"
CREDIT = "Source: USAspending.gov, US Department of the Treasury"

Column = tuple[str, Any, str]
_META: list[Column] = [
    ("_batch_id", StringType(), "Pipeline run that loaded it"),
    ("_ingested_at", TimestamptzType(), "When it was loaded (UTC)"),
]
_KIND: Column = ("dataset", StringType(), "month, state, country, agency, industry or company")
_YEAR: Column = (
    "fiscal_year",
    IntegerType(),
    "Fiscal year of the US government: 2025 is October 2024 to September 2025",
)
_AMOUNT: Column = (
    "amount_usd",
    DoubleType(),
    "Value of the contracts, US dollars: promised, not yet paid. Below zero when more was cancelled than signed",
)
_COMPLETE: Column = ("is_complete", BooleanType(), "Whether all is published. The armed forces publish 90 days late")
_FIGURES: list[Column] = [
    _YEAR,
    _AMOUNT,
    ("share_pct", DoubleType(), "Its part of all contracts of the year, %"),
]
_CHANGE: list[Column] = [
    ("change_1y_pct", DoubleType(), "Change to the year before, %. Below zero: less. Empty until the year is complete"),
    _COMPLETE,
]
_SEEN: list[Column] = [
    ("first_year", IntegerType(), "First fiscal year with a value"),
    ("last_year", IntegerType(), "Newest fiscal year with a value"),
]


def _schema(columns: list[Column], key: int = 0) -> Schema:
    """The first ``key`` columns are required and identify a row."""
    return Schema(
        *[NestedField(i, name, kind, required=i <= key, doc=doc) for i, (name, kind, doc) in enumerate(columns, 1)],
        identifier_field_ids=list(range(1, key + 1)),
    )


BRONZE_SCHEMA = _schema(
    [
        _KIND,
        ("fiscal_year", StringType(), "Fiscal year that was asked for"),
        *((c, StringType(), "As delivered") for c in ("code", "name", "amount", "population")),
        *_META,
    ]
)
SILVER_SCHEMA = _schema(
    [
        _KIND,
        _YEAR,
        ("code", StringType(), "Code of the place, agency, industry or company, or month of the fiscal year"),
        ("name", StringType(), "Name as delivered"),
        _AMOUNT,
        ("population", LongType(), "People at the census of 2020, for states"),
        *_META,
    ]
)
REJECTS_SCHEMA = _schema(
    [
        _KIND,
        _YEAR,
        ("code", StringType(), "Code as delivered"),
        ("name", StringType(), "Name as delivered"),
        ("amount", StringType(), "Amount as delivered"),
        ("reason", StringType(), "Why it was set aside"),
        *_META,
    ]
)
_NOTE = f"Contracts only, without grants and loans, as promised in the year. {CREDIT}"


def _joined(name: str, dim: str) -> Column:
    return (name, StringType(), f"Joins to {dim.split('.')[1]}")


GOLD: dict[str, tuple[Schema, str]] = {
    DIM_PLACE: (
        _schema(
            [
                ("place_code", StringType(), "US-VA for a state or territory, DEU for a country abroad"),
                ("place_name", StringType(), "Such as Virginia or Germany"),
                ("kind", StringType(), "state (with the capital, DC), territory or country (abroad)"),
                ("state_code", StringType(), "Two letters, such as VA. Empty abroad"),
                ("country_code", StringType(), "Three letters, such as DEU. USA for states and territories"),
                ("population", LongType(), "People at the census of 2020. Empty abroad"),
                *_SEEN,
            ],
            key=1,
        ),
        f"Where the work for US government contracts is done. Join on place_code. {CREDIT}",
    ),
    DIM_AGENCY: (
        _schema(
            [
                ("agency_code", StringType(), "Short name, such as DOD"),
                ("agency_name", StringType(), "Such as Department of Defense"),
                *_SEEN,
            ],
            key=1,
        ),
        f"Parts of the US government that sign contracts. Join on agency_code. {CREDIT}",
    ),
    DIM_INDUSTRY: (
        _schema(
            [
                ("industry_code", StringType(), "Code of the industry classification NAICS"),
                ("industry_name", StringType(), "Such as Aircraft Manufacturing"),
                ("sector", StringType(), "Such as Manufacturing or Construction"),
                *_SEEN,
            ],
            key=1,
        ),
        f"Industries that the US government buys from. Join on industry_code. {CREDIT}",
    ),
    DIM_COMPANY: (
        _schema(
            [
                ("uei", StringType(), "The US government's number of a registration"),
                ("registered_name", StringType(), "Name in the register, such as LOCKHEED MARTIN CORP"),
                (
                    "company",
                    StringType(),
                    "Name in capitals without Inc. or Corp., such as LOCKHEED MARTIN. A large company has several "
                    "registrations: group by this column",
                ),
                *_SEEN,
            ],
            key=1,
        ),
        f"Companies with large US government contracts. Join on uei and group by company. {CREDIT}",
    ),
    PLACE: (
        _schema(
            [
                _joined("place_code", DIM_PLACE),
                *_FIGURES,
                ("usd_per_person", DoubleType(), "Contracts for each person who lives there. Empty abroad"),
                *_CHANGE,
            ],
            key=2,
        ),
        f"US government contracts by the place of the work and fiscal year. Join dim_place on place_code. {_NOTE}",
    ),
    AGENCY: (
        _schema([_joined("agency_code", DIM_AGENCY), *_FIGURES, *_CHANGE], key=2),
        f"US government contracts by agency and fiscal year. Join dim_agency on agency_code. {_NOTE}",
    ),
    INDUSTRY: (
        _schema([_joined("industry_code", DIM_INDUSTRY), *_FIGURES, *_CHANGE], key=2),
        "US government contracts by industry and fiscal year, the 200 largest of each year. Join dim_industry on "
        f"industry_code. {_NOTE}",
    ),
    COMPANY: (
        _schema(
            [
                _joined("uei", DIM_COMPANY),
                *_FIGURES,
                ("size_rank", IntegerType(), "1 is the registration with the most in the year"),
                *_CHANGE,
            ],
            key=2,
        ),
        "US government contracts by company and fiscal year since 2023, the 300 largest registrations of each year. "
        f"Join dim_company on uei, and add up by its column company. {_NOTE}",
    ),
    MONTH: (
        _schema(
            [
                ("month", DateType(), "First day of the month"),
                _YEAR,
                _AMOUNT,
                ("so_far_usd", DoubleType(), "Sum since the start of the fiscal year in October. Never add months"),
                _COMPLETE,
            ],
            key=1,
        ),
        f"All US government contracts by month. {_NOTE}",
    ),
}


def _t(ident: str) -> str:
    return f"lakehouse.{ident}"


def years(p: dict[str, Any], today: dt.date | None = None) -> range:
    now = fiscal_year(today or dt.datetime.now(dt.UTC).date())
    last = int(p["end_year"] or now)
    if not 1 <= int(p["years"]) <= 30:
        raise ValueError("years must be from 1 to 30")
    if not FIRST_YEAR <= last <= now:
        raise ValueError(f"end_year must be from {FIRST_YEAR} to {now}")
    return range(max(last - int(p["years"]) + 1, FIRST_YEAR), last + 1)


# ---------------------------------------------------------------------------------------------- steps
def ingest(ctx: StepContext, transport: Any = None, wait_s: float = 1.0) -> StepOutcome:
    ensure_namespace(ctx.catalog, "brz_contracts", {"comment": f"Bronze: contracts as delivered. {CREDIT}"})
    tbl = ensure_table(ctx.catalog, BRONZE, BRONZE_SCHEMA, properties={"comment": f"As delivered. {CREDIT}"})
    rows: list[Row] = []
    asked = years(ctx.params)
    with Site(get_settings().usaspending_url, transport, wait_s) as site:
        for year in asked:
            new = [{**r, "fiscal_year": str(year)} for r in site.year(year)]
            missing = sorted({"month", "state", "country", "agency", "industry"} - {str(r["dataset"]) for r in new})
            # A year that has just begun can be empty.
            begun = year == asked[-1] and not new
            if not ctx.quality(BRONZE, f"{year} has every kind of sum", begun or not missing, missing or "all", "all"):
                raise DataQualityError(f"USAspending.gov has nothing by {', '.join(missing)} for {year}")
            rows += new
            ctx.log(f"{len(new)} sums of the fiscal year {year}")
    if not ctx.quality(BRONZE, "the source has contracts", bool(rows), len(rows), "> 0"):
        raise DataQualityError("USAspending.gov has no contracts for these years")
    names = [f.name for f in BRONZE_SCHEMA.fields if not f.name.startswith("_")]
    data = pa.Table.from_pylist(rows, schema=pa.schema([(c, pa.string()) for c in names]))
    now = pa.scalar(dt.datetime.now(dt.UTC), pa.timestamp("us", tz="UTC"))
    for name, value in (("_batch_id", ctx.run_id), ("_ingested_at", now)):
        data = data.append_column(name, pa.repeat(value, data.num_rows))
    tbl.append(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SOURCE], [BRONZE])
    return StepOutcome(rows_in=len(rows), rows_out=len(rows), message=f"{len(rows)} sums of {len(asked)} years")


def refine(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "slv_contracts", {"comment": f"Silver: checked contracts. {CREDIT}"})
    tbl = ensure_table(ctx.catalog, SILVER, SILVER_SCHEMA, properties={"comment": f"Checked sums. {CREDIT}"})
    rejects = ensure_table(
        ctx.catalog, REJECTS, REJECTS_SCHEMA, properties={"comment": "Rows of the newest answers that were set aside"}
    )
    con = duckdb.connect()
    con.register("batch", ctx.sql(f"SELECT * FROM {_t(BRONZE)}"))  # noqa: S608
    con.execute(f"CREATE TABLE sorted AS {sql.SILVER_SQL}")
    good = con.sql(
        "SELECT * EXCLUDE (reason, raw_amount) FROM sorted WHERE reason IS NULL ORDER BY dataset, fiscal_year, code"
    ).to_arrow_table()
    bad = con.sql(
        "SELECT dataset, fiscal_year, code, name, raw_amount AS amount, reason, _batch_id, _ingested_at FROM sorted "
        "WHERE reason IS NOT NULL ORDER BY 1, 2, 3"
    ).to_arrow_table()
    n = good.num_rows + bad.num_rows
    if not ctx.quality(SILVER, "less than 5% of the rows set aside", bad.num_rows < 0.05 * n, bad.num_rows, f"of {n}"):
        raise DataQualityError(f"{bad.num_rows} of {n} rows broke a rule, so the source may have changed")
    if bad.num_rows:
        ctx.log(f"Set {bad.num_rows} rows aside in {REJECTS}", "WARN")
    validate(ctx, SILVER, SILVER_CONTRACT, good)
    for table, data in ((rejects, bad), (tbl, good)):
        table.overwrite(conform(data, table), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([BRONZE], [SILVER, REJECTS])
    return StepOutcome(rows_in=n, rows_out=good.num_rows, message=f"{good.num_rows} sums, {bad.num_rows} set aside")


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_contracts", {"comment": f"Gold: US government contracts. {CREDIT}"})
    con = duckdb.connect()
    con.register("observations", ctx.sql(f"SELECT * FROM {_t(SILVER)}"))  # noqa: S608
    con.register("sectors", pa.table({"prefix": list(SECTORS), "sector": list(SECTORS.values())}))
    con.create_function("written", sql.written, ["VARCHAR"], "VARCHAR")
    con.execute(sql.SUMS_SQL)
    ((n, agencies_off, places_off),) = con.execute(sql.CHECKS_SQL).fetchall()
    checks = [
        ctx.quality(AGENCY, "agencies add up to all contracts", n > 0 and not agencies_off, agencies_off, f"0 of {n}"),
        ctx.quality(PLACE, "states and countries add up to all contracts", n > 0 and not places_off, places_off, "0"),
    ]
    if not all(checks):
        raise DataQualityError("the sums by month, agency and place do not fit together")
    ((loaded,),) = con.execute("SELECT CAST(max(timezone('UTC', _ingested_at)) AS DATE) FROM observations").fetchall()
    queries: dict[str, tuple[str, dict[str, Any]]] = {
        DIM_PLACE: (sql.DIM_PLACE_SQL, {"territories": list(TERRITORIES)}),
        DIM_AGENCY: (sql.DIM_AGENCY_SQL, {}),
        DIM_INDUSTRY: (sql.DIM_INDUSTRY_SQL, {}),
        DIM_COMPANY: (sql.DIM_COMPANY_SQL, {}),
        PLACE: (sql.FACT_PLACE_SQL, {}),
        AGENCY: (sql.fact_sql("agency", "agency_code"), {}),
        INDUSTRY: (sql.fact_sql("industry", "industry_code"), {}),
        COMPANY: (sql.FACT_COMPANY_SQL, {}),
        MONTH: (sql.FACT_MONTH_SQL, {"loaded": loaded}),
    }
    built = {ident: con.execute(query, params).to_arrow_table() for ident, (query, params) in queries.items()}
    validate(ctx, DIM_PLACE, PLACE_CONTRACT, built[DIM_PLACE])
    for ident in (PLACE, AGENCY, INDUSTRY, COMPANY, MONTH):
        validate(ctx, ident, fact(GOLD[ident][0].fields[0].name), built[ident])
    # Only after every check: a run that fails leaves Gold as it was. The dimensions go first, so that no fact is
    # without its place or company in between.
    for ident, data in built.items():
        schema, comment = GOLD[ident]
        tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": comment})
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SILVER], list(built))
    return StepOutcome(
        rows_in=con.execute("SELECT count(*) FROM observations").fetchall()[0][0],
        rows_out=sum(built[t].num_rows for t in (PLACE, AGENCY, INDUSTRY, COMPANY, MONTH)),
        snapshot_id=ctx.catalog.load_table(PLACE).current_snapshot().snapshot_id,
        message=f"{n} fiscal years, {built[DIM_PLACE].num_rows} places, {built[DIM_COMPANY].num_rows} registrations",
    )


pipeline = Pipeline(
    name="contracts_medallion",
    title="US government contracts: Bronze → Silver → Gold",
    description="Loads what the US government buys, by agency, industry, company, month and place of the work, from "
    "the US Treasury's site USAspending.gov, and builds a location dimension of states and countries, shares, "
    "contracts for each person and yearly changes in Gold.",
    domain="contracts",
    example="Which companies got the most US government contracts in 2025?",
    refresh=Refresh("40 8 * * 1", params={"years": 3}),
    joins=(
        Join(PLACE, DIM_PLACE, "place_code"),
        Join(AGENCY, DIM_AGENCY, "agency_code"),
        Join(INDUSTRY, DIM_INDUSTRY, "industry_code"),
        Join(COMPANY, DIM_COMPANY, "uei"),
        Join(DIM_PLACE, "gld_countries.dim_country", "country_code"),
        Join(DIM_PLACE, "gld_us_banks.dim_state", "state_code"),
    ),
    topics=(
        "government contract",
        "federal contract",
        "defense contract",
        "military contract",
        "contractor",
        "procurement",
        "government buy",
        "government buys",
        "public purchases",
        "awarded contracts",
        "usaspending",
        "pentagon",
    ),
    params=[
        Param("years", "integer", 10, "How many fiscal years to load, up to the last one"),
        Param("end_year", "integer", None, "Last fiscal year to load. Empty: the current one"),
    ],
    steps=[
        Step("ingest", "Ask for the sums of each fiscal year and append them", ingest, [SOURCE], [BRONZE]),
        Step("refine", "Check each sum, set bad ones aside", refine, [BRONZE], [SILVER, REJECTS]),
        Step(
            "build_gold",
            "Build places, agencies, industries and companies with their years",
            build_gold,
            [SILVER],
            list(GOLD),
        ),
    ],
    validate=lambda p: (years(p), None)[1],
)
