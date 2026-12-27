"""Nonprofits: every tax-exempt organization of the USA with its field, revenue and assets → Bronze → Silver → Gold
(ADR-0212).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_nonprofits.organizations_raw``   rows of the four files as delivered, as text, without contact persons and
  streets
* ``slv_nonprofits.organizations``       typed, one row for each organization
* ``gld_nonprofits.dim_activity``        what organizations do: 26 fields and 640 activities
* ``gld_nonprofits.fct_organization``    each organization with names in place of codes
* ``gld_nonprofits.fct_state_field``     organizations, revenue and assets by state and field
* ``gld_nonprofits.fct_field_year``      organizations of today by the year they were recognized
"""

from __future__ import annotations

import datetime as dt
from typing import Any

import duckdb
import pyarrow as pa
import pyarrow.compute as pc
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
from pyiceberg.types import BooleanType, DateType, IntegerType, LongType, NestedField, StringType, TimestamptzType

from . import rules, source
from . import transforms as sql

RAW, ORGANIZATIONS = "brz_nonprofits.organizations_raw", "slv_nonprofits.organizations"
ACTIVITY, ORGANIZATION, STATE_FIELD, FIELD_YEAR = (
    f"gld_nonprofits.{name}" for name in ("dim_activity", "fct_organization", "fct_state_field", "fct_field_year")
)
SOURCE = "https://www.irs.gov/charities-non-profits/exempt-organizations-business-master-file-extract-eo-bmf"
CREDIT = "Source: Internal Revenue Service, Exempt Organizations Business Master File"
KEPT = 0.9  # a new list has at least this share of the organizations of the last one

Column = tuple[str, Any, str]
_TEXT, _INT, _BIG = StringType(), IntegerType(), LongType()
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
        ("version", _TEXT, "Name of the file, and when the IRS wrote it"),
        *((name, _TEXT, "As delivered") for name in source.COLUMNS),
        *_META,
    ]
)
_EIN: Column = ("ein", _TEXT, "Number for the tax office (EIN), nine digits")
_NAME: Column = ("name", _TEXT, "Name in capitals, such as AMERICAN NATIONAL RED CROSS")
_MONEY: list[Column] = [
    (
        "revenue_usd",
        _BIG,
        "Revenue in the tax year, US dollars. Empty: not told, as for churches and private foundations. 0: no return "
        "with numbers, because it takes in less than 50,000",
    ),
    ("receipts_usd", _BIG, "All money that came in, also from sales of shares, before costs. Not revenue"),
    ("assets_usd", _BIG, "What it owned at the end of the tax year, US dollars. Empty: not told"),
]
_FIELD: list[Column] = [
    ("field_code", _TEXT, "Letter of the field"),
    ("field", _TEXT, "Field, such as Education or Health Care. Not told for 29% of them, many large ones too"),
]
_STATE: Column = ("state_code", _TEXT, "State such as TX, or DC. Empty: abroad or an island. Joins to dim_state")
SILVER_SCHEMA = _schema(
    [
        _EIN,
        _NAME,
        ("second_name", _TEXT, "Another name, or that of the local group"),
        ("city", _TEXT, "City in capitals"),
        ("state", _TEXT, "State or territory of the address"),
        ("zip_code", _TEXT, "First five digits"),
        ("subsection", _TEXT, "Section of the tax law, such as 03 for 501(c)(3)"),
        ("kind", _TEXT, "The same in words"),
        ("charity_type", _TEXT, "Church, school, hospital, private foundation, other public charity, or no charity"),
        ("gifts_are_deductible", BooleanType(), "Givers can deduct a gift from their taxes"),
        ("group_number", _TEXT, "Number of the group that it belongs to"),
        ("recognized_year", _INT, "Year in which the IRS recognized it"),
        ("tax_year_end", DateType(), "End of the tax year of the figures"),
        *_MONEY,
        ("activity_code", _TEXT, "Activity (NTEE), or the letter of the field, or Z where not told"),
        *_META,
    ],
    key=1,
)
_LARGEST: list[Column] = [
    ("organizations", _BIG, "How many"),
    ("charities", _BIG, "Those that are charities, churches, schools or foundations, section 501(c)(3)"),
    ("with_revenue", _BIG, "Those with a revenue above zero"),
    (
        "revenue_usd",
        _BIG,
        "Their revenue together. Money that one gives to another counts for both. It counts where the head office is",
    ),
    ("assets_usd", _BIG, "Their assets together"),
    ("largest", _TEXT, "The one with the most revenue"),
    ("largest_revenue_usd", _BIG, "Its revenue"),
]
_JOIN = "Joins to dim_activity on activity_code"
# Table: columns, how many of them are the key, comment, contract
GOLD: dict[str, tuple[Schema, str, Any]] = {
    ident: (_schema(columns, key), f"{comment}. {CREDIT}", contract)
    for ident, columns, key, comment, contract in (
        (
            ACTIVITY,
            [
                ("activity_code", _TEXT, "Code (NTEE), such as B43. A letter alone is a whole field"),
                ("activity", _TEXT, "Activity, such as University or Technological Institute"),
                *_FIELD,
            ],
            1,
            "What nonprofits do: 26 fields and their activities",
            rules.ACTIVITY,
        ),
        (
            ORGANIZATION,
            [
                _EIN,
                _NAME,
                ("second_name", _TEXT, "Another name, or that of the local group"),
                ("city", _TEXT, "City in capitals, such as NEW YORK"),
                _STATE,
                ("zip_code", _TEXT, "First five digits"),
                *_FIELD,
                ("activity_code", _TEXT, f"Activity (NTEE). {_JOIN}"),
                ("activity", _TEXT, "Activity, such as University or Technological Institute"),
                ("kind", _TEXT, "Kind by tax law, such as Labor union or farm organization"),
                (
                    "charity_type",
                    _TEXT,
                    "church, school, hospital or medical research, private foundation, supports another charity, "
                    "public charity, or no charity",
                ),
                ("gifts_are_deductible", BooleanType(), "Givers can deduct a gift from their taxes"),
                ("is_in_a_group", BooleanType(), "Local member of a larger one, such as a lodge or a parish"),
                ("recognized_year", _INT, "Year in which the IRS recognized it. It can be older"),
                ("tax_year_end", DateType(), "End of the tax year of the figures. Not the same for all"),
                *_MONEY,
            ],
            1,
            "Each nonprofit (tax-exempt organization) of the USA by name: charities, churches, private foundations, "
            "unions and clubs, with its newest revenue and assets. Many small churches are not in the list",
            rules.ORGANIZATION,
        ),
        (
            STATE_FIELD,
            [("state_code", _TEXT, "State such as TX, or DC. Joins to dim_state"), *_FIELD, *_LARGEST],
            2,
            "Totals of nonprofits of today by state and field. Add up the fields for a state. Single organizations, "
            "such as the largest foundations, are in fct_organization",
            rules.STATE_FIELD,
        ),
        (
            FIELD_YEAR,
            [("year", _INT, "Year in which the IRS recognized them, since 1950"), *_FIELD, _LARGEST[0]],
            2,
            "Nonprofits that exist today, by the year they were recognized and field. Those that ended since are not "
            "in it, so old years are too small and it is no count of all that were founded",
            rules.FIELD_YEAR,
        ),
    )
}


# ---------------------------------------------------------------------------------------------- helpers
def _stamped(ctx: StepContext, rows: pa.Table, **values: Any) -> pa.Table:
    now = pa.scalar(dt.datetime.now(dt.UTC), pa.timestamp("us", tz="UTC"))
    for name, value in (values | {"_batch_id": ctx.run_id, "_ingested_at": now}).items():
        rows = rows.append_column(name, pa.repeat(value, rows.num_rows))
    return rows


def _connect() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.register("activities", pa.Table.from_pylist(source.activities()))
    con.register("states", pa.table({"state_code": list(STATES)}))
    return con


def _count(ctx: StepContext, ident: str) -> int:
    return ctx.sql(f"SELECT count(*) AS n FROM {_t(ident)}").to_pylist()[0]["n"]  # noqa: S608


# ---------------------------------------------------------------------------------------------- steps
def ingest(ctx: StepContext, transport: Any = None, wait_s: float = 1.0) -> StepOutcome:
    ensure_namespace(ctx.catalog, "brz_nonprofits", {"comment": f"Bronze: nonprofits as delivered. {CREDIT}"})
    comment = f"As delivered, without the contact person and the street. {CREDIT}"
    tbl = ensure_table(ctx.catalog, RAW, RAW_SCHEMA, properties={"comment": comment})
    known = {r["version"] for r in ctx.sql(f"SELECT DISTINCT version FROM {_t(RAW)}").to_pylist()}  # noqa: S608
    url, parts = get_settings().nonprofits_url.rstrip("/"), []
    with source.client(transport) as http:
        files = source.newest(http, url, wait_s)
        if {f.version for f in files} == known:
            ctx.log("This edition is loaded already")
            return StepOutcome(rows_in=0, rows_out=0, message="no file has changed")
        # All four, because an organization that moves to another state can change its file.
        for file in files:
            rows = source.load(http, url, file, wait_s)
            parts.append(conform(_stamped(ctx, rows, file=file.name, version=file.version), tbl))
            ctx.log(f"{file.version}: {rows.num_rows} organizations")
    n = sum(p.num_rows for p in parts)
    tbl.overwrite(pa.concat_tables(parts), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SOURCE], [RAW])
    return StepOutcome(rows_in=n, rows_out=n, message=f"{n} organizations")


def refine(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "slv_nonprofits", {"comment": f"Silver: checked nonprofits. {CREDIT}"})
    tbl = ensure_table(
        ctx.catalog, ORGANIZATIONS, SILVER_SCHEMA, properties={"comment": f"Nonprofits, typed. {CREDIT}"}
    )
    before = _count(ctx, ORGANIZATIONS)
    con = _connect()
    con.register("raw", ctx.sql(f"SELECT * FROM {_t(RAW)}"))  # noqa: S608
    rows = con.sql(sql.SILVER_SQL).to_arrow_table()
    twice = rows.num_rows - len(pc.unique(rows["ein"]))
    checks = [
        ctx.quality(ORGANIZATIONS, "each organization is there once", not twice, twice, 0),
        ctx.quality(
            ORGANIZATIONS, "no large part got lost", rows.num_rows >= KEPT * before, rows.num_rows, f"about {before}"
        ),
    ]
    if not all(checks):
        raise DataQualityError(f"{rows.num_rows} organizations, {twice} of them twice, and {before} were there before")
    tbl.overwrite(conform(_stamped(ctx, rows), tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([RAW], [ORGANIZATIONS])
    return StepOutcome(rows_in=rows.num_rows, rows_out=rows.num_rows, message=f"{rows.num_rows} organizations")


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_nonprofits", {"comment": f"Gold: nonprofits of the USA. {CREDIT}"})
    con = _connect()
    con.register("organizations", ctx.sql(f"SELECT * FROM {_t(ORGANIZATIONS)}"))  # noqa: S608
    con.execute(f"CREATE TABLE gold AS {sql.ORGANIZATIONS_SQL}")
    ready = {
        ACTIVITY: con.sql("SELECT * FROM activities ORDER BY 1").to_arrow_table(),
        ORGANIZATION: con.sql("SELECT * FROM gold ORDER BY ein").to_arrow_table(),
        STATE_FIELD: con.sql(sql.STATE_FIELD_SQL).to_arrow_table(),
        FIELD_YEAR: con.sql(sql.FIELD_YEAR_SQL).to_arrow_table(),
    }
    # Everything is checked before the first table changes.
    for ident, data in ready.items():
        validate(ctx, ident, GOLD[ident][2], data)
    for ident, data in ready.items():
        schema, comment, _ = GOLD[ident]
        tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": comment})
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([ORGANIZATIONS], list(GOLD))
    n = ready[ORGANIZATION].num_rows
    revenue = (pc.sum(ready[ORGANIZATION]["revenue_usd"]).as_py() or 0) / 1e9
    return StepOutcome(
        rows_in=n,
        rows_out=sum(data.num_rows for data in ready.values()),
        snapshot_id=ctx.catalog.load_table(ORGANIZATION).current_snapshot().snapshot_id,
        message=f"{n:,} organizations with a revenue of {revenue:,.0f} billion USD",
    )


_STATE_DIM = "gld_us_banks.dim_state"
pipeline = Pipeline(
    name="nonprofits_medallion",
    title="US nonprofits: Bronze → Silver → Gold",
    description="Loads the list of all two million tax-exempt organizations of the USA from the Internal Revenue "
    "Service: charities, churches, foundations, universities, hospitals, unions and clubs, with their field, newest "
    "revenue and assets. Builds a table with names in place of codes and totals by state and field in Gold. Contact "
    "persons and streets are not stored.",
    domain="nonprofits",
    example="Which nonprofits have the most revenue?",
    refresh=Refresh("40 9 * * 5"),
    joins=(
        Join(ORGANIZATION, ACTIVITY, "activity_code"),
        Join(ORGANIZATION, _STATE_DIM, "state_code"),
        Join(STATE_FIELD, _STATE_DIM, "state_code"),
    ),
    topics=(
        "nonprofit",
        "non-profit",
        "charity",
        "charities",
        "foundations",
        "tax-exempt",
        "churches",
        "501(c)",
        "labor unions",
    ),
    steps=[
        Step("ingest", "Download the four files when the list is new", ingest, [SOURCE], [RAW]),
        Step("refine", "Give types and words, and compare with the last list", refine, [RAW], [ORGANIZATIONS]),
        Step("build_gold", "Add names and totals", build_gold, [ORGANIZATIONS], list(GOLD)),
    ],
)
