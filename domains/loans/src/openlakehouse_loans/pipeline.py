"""Loans medallion pipeline: every loan that the US Small Business Administration (SBA) backed since 1991, and how it
ended → Bronze → Silver → Gold (ADR-0172).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_loans.loans_raw``         the loans as delivered, as text, one partition for each file. Without the borrower
* ``slv_loans.loans``             checked loans, typed
* ``slv_loans.rejects``           rows that were set aside, with the reason
* ``gld_loans.dim_lender``        lenders, with the number of the bank
* ``gld_loans.dim_industry``      industries and their sectors
* ``gld_loans.fct_loan``          one row for each loan: how much, for what, where, at what rate, and how it ended
* ``gld_loans.fct_year``, ``fct_state_year``, ``fct_industry_year``, ``fct_lender_year``, ``fct_franchise``
                                  the same figures counted by year, state, industry, lender and franchise
* ``gld_loans.fct_age``           how many loans of a year had failed 1, 2, 3 ... years after they were approved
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
    Pipeline,
    Refresh,
    Step,
    StepContext,
    StepOutcome,
)
from openlakehouse.quality import validate
from pyiceberg.expressions import AlwaysTrue, EqualTo, In, Not
from pyiceberg.partitioning import PartitionField, PartitionSpec
from pyiceberg.schema import Schema
from pyiceberg.transforms import IdentityTransform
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

from . import source
from . import transforms as sql
from .rules import AGE_CONTRACT, FACT_CONTRACT, INDUSTRY_CONTRACT, LENDER_CONTRACT, LOAN_CONTRACT

BRONZE = "brz_loans.loans_raw"
SILVER = "slv_loans.loans"
REJECTS = "slv_loans.rejects"
DIM_LENDER = "gld_loans.dim_lender"
DIM_INDUSTRY = "gld_loans.dim_industry"
LOAN = "gld_loans.fct_loan"
AGE = "gld_loans.fct_age"
YEAR, STATE_YEAR, INDUSTRY_YEAR, LENDER_YEAR, FRANCHISE = (f"gld_loans.{name}" for name in sql.FACTS)
SOURCE = "https://data.sba.gov"
CREDIT = "Source: US Small Business Administration, 7(a) & 504 FOIA"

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


def _t(ident: str) -> str:
    return f"lakehouse.{ident}"


# The file is the first column of Bronze and Silver, and one partition: a file is replaced as a whole.
BY_PART = PartitionSpec(PartitionField(source_id=1, field_id=1000, transform=IdentityTransform(), name="part"))
BY_YEAR = PartitionSpec(PartitionField(source_id=2, field_id=1000, transform=IdentityTransform(), name="fiscal_year"))
_PART: Column = ("part", StringType(), "Program and first fiscal year of the file, such as 7a 2020")
_PROGRAM: Column = (
    "program",
    StringType(),
    "7a: a bank lends and the SBA guarantees up to 85%. 504: a development company and a bank lend together for "
    "buildings and machines; the amount is that of the development company",
)
_FISCAL: Column = ("fiscal_year", IntegerType(), "Fiscal year of the approval: 2026 began on 2025-10-01")

BRONZE_SCHEMA = _schema([_PART, _PROGRAM, *((c, StringType(), "As delivered") for c in source.COLUMNS), *_META])
_ABOUT: dict[str, Column] = {
    c[0]: c
    for c in [
        ("lender_id", StringType(), "Lender that has the loan now. Joins to dim_lender"),
        ("industry_code", StringType(), "Industry, six digits (NAICS). Joins to dim_industry"),
        ("state_code", StringType(), "State or territory of the business, such as TX"),
        ("county", StringType(), "County of the business"),
        ("congressional_district", StringType(), "Congressional district of the business"),
        ("franchise_code", StringType(), "Code of the franchise. Empty: the business is no franchise"),
        ("franchise", StringType(), "Franchise, such as DAIRY QUEEN"),
        ("amount_usd", DoubleType(), "Amount of the loan, US dollars of that time"),
        ("guaranteed_usd", DoubleType(), "Part that the SBA guarantees. Only 7a"),
        ("partner_amount_usd", DoubleType(), "What the bank lent beside it. Only 504"),
        ("interest_rate_pct", DoubleType(), "Interest rate at the start, percent. Only 7a, from fiscal year 2009"),
        ("interest_kind", StringType(), "variable or fixed. Only 7a, from fiscal year 2009"),
        (
            "term_months",
            IntegerType(),
            "Months until it has to be paid back. For most loans that failed, the SBA put the months that they lasted "
            "here instead: do not compare it between good and bad loans, and do not predict from it",
        ),
        ("processing_method", StringType(), "Kind of approval, such as SBA Express Program"),
        ("business_type", StringType(), "corporation, partnership or individual"),
        (
            "business_age",
            StringType(),
            "Age of the business as the lender reported it. The categories changed over the years, and before 2018 "
            "most lenders sent the same one: do not compare years",
        ),
        ("is_credit_line", BooleanType(), "It can be drawn again after paying back. Only 7a"),
        ("has_collateral", BooleanType(), "The lender reported a collateral"),
        ("jobs", IntegerType(), "Jobs created or kept, as the lender expected them. Nobody checks this"),
        (
            "outcome",
            StringType(),
            "paid in full, charged off (it failed), being repaid, cancelled, not paid out, closed",
        ),
        ("first_paid_out_on", DateType(), "First day that money was paid out"),
        ("paid_in_full_on", DateType(), "Day when it was paid back"),
        ("charged_off_on", DateType(), "Day when the SBA gave it up"),
        ("charged_off_usd", DoubleType(), "What was lost, with the part that was not guaranteed. 0: nothing"),
        ("is_resold", BooleanType(), "The bank sold it to investors. Only 7a"),
        ("as_of", DateType(), "Day of this edition: the outcome is that of this day"),
    ]
}
_APPROVED: Column = ("approved_on", DateType(), "Day when it was approved")
SILVER_SCHEMA = _schema(
    [
        _PART,
        _PROGRAM,
        _FISCAL,
        _APPROVED,
        ("lender_name", StringType(), "Lender"),
        ("lender_city", StringType(), "City of the lender"),
        ("lender_state", StringType(), "State of the lender"),
        ("bank_id", LongType(), "Number of the bank's FDIC certificate"),
        ("credit_union_id", LongType(), "Number of the credit union (NCUA)"),
        ("partner_name", StringType(), "Bank that lent beside a 504 loan"),
        ("industry", StringType(), "Name of the industry"),
        *_ABOUT.values(),
        *_META,
    ]
)
REJECTS_SCHEMA = _schema(
    [
        _PART,
        ("approval_date", StringType(), "Day as delivered"),
        ("amount", StringType(), "Amount as delivered"),
        ("loan_status", StringType(), "Status as delivered"),
        ("reason", StringType(), "Why it was set aside"),
        *_META,
    ]
)
_FIGURES: list[Column] = [
    ("loans", LongType(), "Loans that were approved, also those that were cancelled later"),
    ("amount_usd", DoubleType(), "Their amount, US dollars of that time"),
    ("paid_out", LongType(), "Loans that were paid out"),
    ("paid_in_full", LongType(), "Loans that were paid back"),
    ("charged_off", LongType(), "Loans that failed: the SBA gave them up"),
    (
        "charged_off_pct",
        DoubleType(),
        "charged_off as % of paid_out. Loans of the last ten years can still fail: compare years with fct_age. For "
        "several rows together, divide the sums: do not average this",
    ),
    ("charged_off_usd", DoubleType(), "What was lost, US dollars"),
    ("loss_pct", DoubleType(), "charged_off_usd as % of the amount that was paid out"),
    ("avg_amount_usd", DoubleType(), "Average amount of a loan"),
    ("avg_interest_rate_pct", DoubleType(), "Average interest rate at the start. Only 7a, from fiscal year 2009"),
    ("jobs", LongType(), "Jobs created or kept, as the lenders expected them. Nobody checks this"),
]
_NOTE = "Loans to small businesses in the USA that the Small Business Administration backed, since fiscal year 1991"
GOLD: dict[str, tuple[Schema, str]] = {
    DIM_LENDER: (
        _schema(
            [
                ("lender_id", StringType(), "Number that the SBA gives the lender"),
                ("lender_name", StringType(), "Name"),
                ("city", StringType(), "City"),
                ("state_code", StringType(), "State, such as NY"),
                ("kind", StringType(), "bank, credit union, certified development company, other lender"),
                ("bank_id", LongType(), "FDIC certificate. Joins to gld_us_banks.dim_bank"),
                ("credit_union_id", LongType(), "Number of the credit union (NCUA)"),
                ("first_loan_on", DateType(), "Approval of its first loan"),
                ("last_loan_on", DateType(), "Approval of its newest loan"),
            ],
            key=1,
        ),
        "Lenders. When a bank was bought, its old loans are listed under the buyer. Join on lender_id. " + CREDIT,
    ),
    DIM_INDUSTRY: (
        _schema(
            [
                ("industry_code", StringType(), "Six digits (NAICS)"),
                ("industry", StringType(), "Name, such as Full-Service Restaurants"),
                ("sector_code", StringType(), "First two digits"),
                ("sector", StringType(), "Group of industries, such as Hotels and restaurants"),
            ],
            key=1,
        ),
        f"Industries and their sectors. Join on industry_code. {CREDIT}",
    ),
    LOAN: (
        _schema(
            [
                _PROGRAM,
                _FISCAL,
                _APPROVED,
                *_ABOUT.values(),
                ("is_paid_out", BooleanType(), "Money was paid out: neither cancelled nor still waiting"),
                ("is_charged_off", BooleanType(), "It failed. Known only years later: do not predict it from outcome, "
                 "term_months, charged_off_on, charged_off_usd, paid_in_full_on or is_resold"),
            ]
        ),
        f"Every loan, one row each: how much, for what, where, at what rate, and how it ended. {_NOTE}. The borrower "
        f"is not named. {CREDIT}",
    ),
    YEAR: (_schema([_PROGRAM, _FISCAL, *_FIGURES], key=2), f"Loans of each fiscal year. {_NOTE}. {CREDIT}"),
    STATE_YEAR: (
        _schema([_PROGRAM, _ABOUT["state_code"], _FISCAL, *_FIGURES], key=3),
        f"Loans by state of the business and fiscal year. {_NOTE}. {CREDIT}",
    ),
    INDUSTRY_YEAR: (
        _schema([_PROGRAM, _ABOUT["industry_code"], _FISCAL, *_FIGURES], key=3),
        f"Loans by industry and fiscal year. A tenth of the loans, most of them before 2002, has no industry and is "
        f"not here. {_NOTE}. {CREDIT}",
    ),
    LENDER_YEAR: (
        _schema([_PROGRAM, _ABOUT["lender_id"], _FISCAL, *_FIGURES], key=3),
        f"Loans by lender and fiscal year. {_NOTE}. {CREDIT}",
    ),
    FRANCHISE: (
        _schema(
            [
                ("franchise_code", StringType(), "Code of the franchise. A brand can have several"),
                ("franchise", StringType(), "Name, such as DAIRY QUEEN"),
                ("first_year", IntegerType(), "Fiscal year of the first loan"),
                ("last_year", IntegerType(), "Fiscal year of the newest loan"),
                *_FIGURES,
            ],
            key=1,
        ),
        f"Loans to franchise businesses, by brand, all years together. {_NOTE}. {CREDIT}",
    ),
    AGE: (
        _schema(
            [
                _PROGRAM,
                _FISCAL,
                ("years_after_approval", IntegerType(), "1: within the first year after the approval, and so on"),
                ("paid_out", LongType(), "Loans of the year that were paid out"),
                ("charged_off", LongType(), "How many of them had failed by then"),
                ("charged_off_pct", DoubleType(), "The same as % of paid_out"),
            ],
            key=3,
        ),
        "How many loans of a fiscal year had failed a number of years after their approval. Compares old and new years "
        f"fairly: take the same years_after_approval. {_NOTE}. {CREDIT}",
    ),
}  # fmt: skip


# ---------------------------------------------------------------------------------------------- helpers
def _editions(ctx: StepContext) -> dict[str, dt.date]:
    """The day of the edition of each file in Bronze."""
    return {
        r["part"]: dt.date.fromisoformat(r["as_of"])
        for r in ctx.sql(f"SELECT part, max(as_of) AS as_of FROM {_t(BRONZE)} GROUP BY 1 ORDER BY 1").to_pylist()  # noqa: S608
    }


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


def _replace(ctx: StepContext, ident: str, data: pa.Table) -> None:
    schema, comment = GOLD[ident]
    tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": comment})
    tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})


# ---------------------------------------------------------------------------------------------- steps
def ingest(ctx: StepContext, transport: Any = None, wait_s: float = 1.0) -> StepOutcome:
    ensure_namespace(ctx.catalog, "brz_loans", {"comment": f"Bronze: loans as delivered. {CREDIT}"})
    tbl = ensure_table(
        ctx.catalog,
        BRONZE,
        BRONZE_SCHEMA,
        BY_PART,
        properties={"comment": f"As delivered, without name and address of the borrower. {CREDIT}"},
    )
    url, known = get_settings().loans_url.rstrip("/"), _editions(ctx)
    now = pa.scalar(dt.datetime.now(dt.UTC), pa.timestamp("us", tz="UTC"))
    done = {"olh.run_id": ctx.run_id}
    loaded = 0
    with source.client(transport) as http:
        files = source.files(http, url, wait_s)
        for file in files:
            if known.get(file.part) == file.as_of:
                continue
            rows = source.loans(http, url, file, wait_s)
            days = rows["as_of"].unique().to_pylist()
            if not ctx.quality(BRONZE, f"{file.part}: one edition", days == [str(file.as_of)], days, str(file.as_of)):
                raise DataQualityError(f"{file.path} should have the edition of {file.as_of}, but has {days[:3]}")
            stamps = {"part": file.part, "program": file.program, "_batch_id": ctx.run_id, "_ingested_at": now}
            for name, value in stamps.items():
                rows = rows.append_column(name, pa.repeat(value, rows.num_rows))
            # Each file is stored at once, so that a run that is stopped goes on from there.
            tbl.overwrite(conform(rows, tbl), overwrite_filter=EqualTo("part", file.part), snapshot_properties=done)
            loaded += rows.num_rows
            ctx.log(f"{file.part}: {rows.num_rows} loans, edition of {file.as_of}")
        current = [file.part for file in files]
        if gone := sorted(set(known) - set(current)):  # the SBA begins a new file every ten years
            tbl.delete(Not(In("part", current)), snapshot_properties=done)
            ctx.log(f"Removed files that are no longer published: {', '.join(gone)}")
    ctx.lineage([SOURCE], [BRONZE])
    message = f"{loaded} loans" if loaded else "the newest edition is loaded already"
    return StepOutcome(rows_in=loaded, rows_out=loaded, message=message)


def refine(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "slv_loans", {"comment": f"Silver: checked loans. {CREDIT}"})
    tbl = ensure_table(ctx.catalog, SILVER, SILVER_SCHEMA, BY_PART, properties={"comment": f"Checked loans. {CREDIT}"})
    rejects = ensure_table(
        ctx.catalog, REJECTS, REJECTS_SCHEMA, BY_PART, properties={"comment": "Rows that were set aside"}
    )
    aside: list[pa.Table] = []
    total = 0

    def checked() -> Iterable[pa.Table]:
        nonlocal total
        for part in _editions(ctx):
            con = duckdb.connect()
            con.register("batch", ctx.sql(f"SELECT * FROM {_t(BRONZE)} WHERE part = '{part}'"))  # noqa: S608
            con.execute(f"CREATE TABLE sorted AS {sql.SILVER_SQL}")
            ((n, bad),) = con.execute("SELECT count(*), count(reason) FROM sorted").fetchall()
            total += n
            if not ctx.quality(SILVER, f"{part}: less than 1% set aside", bad < 0.01 * n, bad, f"of {n}"):
                raise DataQualityError(f"{bad} of {n} loans of the file {part} broke a rule")
            aside.append(
                con.sql(
                    "SELECT part, raw_date AS approval_date, raw_amount AS amount, raw_status AS loan_status, reason, "
                    "_batch_id, _ingested_at FROM sorted WHERE reason IS NOT NULL ORDER BY 1, 2, 3"
                ).to_arrow_table()
            )
            yield con.sql(
                "SELECT * FROM sorted WHERE reason IS NULL ORDER BY approved_on, lender_id, amount_usd"
            ).to_arrow_table()

    good = _rebuild(ctx, tbl, checked())
    rejects.overwrite(conform(pa.concat_tables(aside), rejects), snapshot_properties={"olh.run_id": ctx.run_id})
    if good < total:
        ctx.log(f"Set {total - good} loans aside in {REJECTS}", "WARN")
    ctx.lineage([BRONZE], [SILVER, REJECTS])
    return StepOutcome(rows_in=total, rows_out=good, message=f"{good} loans, {total - good} set aside")


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_loans", {"comment": f"Gold: loans to small businesses. {CREDIT}"})
    places = {"loans": _t(SILVER)}
    lenders = ctx.sql(sql.DIM_LENDER_SQL.format_map(places))
    industries = ctx.sql(sql.DIM_INDUSTRY_SQL.format_map(places))
    validate(ctx, DIM_LENDER, LENDER_CONTRACT, lenders)
    validate(ctx, DIM_INDUSTRY, INDUSTRY_CONTRACT, industries)
    ((undated, failed),) = [
        tuple(r.values())
        for r in ctx.sql(
            "SELECT count(*) FILTER (charged_off_on IS NULL) AS undated, count(*) AS failed "  # noqa: S608
            f"FROM {_t(SILVER)} WHERE outcome = 'charged off'"
        ).to_pylist()
    ]
    if not ctx.quality(LOAN, "loans that failed have a day", undated <= 0.01 * failed, undated, f"of {failed}"):
        raise DataQualityError(f"{undated} of {failed} loans that failed have no day")

    def loans() -> Iterable[pa.Table]:
        for part in _editions(ctx):
            rows = ctx.sql(sql.LOAN_SQL.format_map(places).replace("$part", f"'{part}'"))
            validate(ctx, LOAN, LOAN_CONTRACT, rows)
            yield rows

    # The dimensions go first, so that no loan is without its lender. The loans are one commit: when a file breaks a
    # rule, the table stays as it was.
    for ident, data in ((DIM_LENDER, lenders), (DIM_INDUSTRY, industries)):
        _replace(ctx, ident, data)
    schema, comment = GOLD[LOAN]
    tbl = ensure_table(ctx.catalog, LOAN, schema, BY_YEAR, properties={"comment": comment})
    total = _rebuild(ctx, tbl, loans())
    fct = {"fct_loan": _t(LOAN)}
    counted = {}
    for name, (query, where) in sql.FACTS.items():
        ident = f"gld_loans.{name}"
        data = counted[ident] = ctx.sql(query.format_map(fct))
        n = ctx.sql(f"SELECT count(*) AS n FROM {_t(LOAN)} WHERE {where}").to_pylist()[0]["n"]  # noqa: S608
        found = sum(data["loans"].to_pylist())
        if not ctx.quality(ident, "has every loan once", n == found, found, str(n)):
            raise DataQualityError(f"{ident} counts {found} loans instead of {n}")
        validate(ctx, ident, FACT_CONTRACT, data)
    ages = ctx.sql(sql.AGE_SQL.format_map(fct))
    validate(ctx, AGE, AGE_CONTRACT, ages)
    for ident, data in {**counted, AGE: ages}.items():
        _replace(ctx, ident, data)
    ctx.lineage([SILVER], list(GOLD))
    return StepOutcome(
        rows_in=total,
        rows_out=total,
        snapshot_id=ctx.catalog.load_table(LOAN).current_snapshot().snapshot_id,
        message=f"{total} loans of {lenders.num_rows} lenders in {industries.num_rows} industries",
    )


pipeline = Pipeline(
    name="loans_medallion",
    title="US small business loans: Bronze → Silver → Gold",
    description="Loads every loan that the US Small Business Administration backed since 1991, two million, with "
    "amount, interest rate, industry, place, lender and how it ended: paid back or failed. Builds lenders, industries, "
    "one row for each loan, and figures by year, state, industry, lender and franchise in Gold.",
    domain="loans",
    example="In which industries do small business loans fail the most often?",
    refresh=Refresh("40 9 * * 3"),
    headlines=(
        Headline("US small business loans of a year (7a)", YEAR, "amount_usd", "fiscal_year", "USD", "program = '7a'"),
    ),
    joins=(
        Join(LOAN, DIM_LENDER, "lender_id"),
        Join(LOAN, DIM_INDUSTRY, "industry_code"),
        Join(LOAN, "gld_us_banks.dim_state", "state_code"),
        Join(STATE_YEAR, "gld_us_banks.dim_state", "state_code"),
        Join(INDUSTRY_YEAR, DIM_INDUSTRY, "industry_code"),
        Join(LENDER_YEAR, DIM_LENDER, "lender_id"),
        Join(DIM_LENDER, "gld_us_banks.dim_bank", "bank_id"),
    ),
    topics=(
        "small business",
        "small businesses",
        "business loan",
        "business loans",
        "small business administration",
        "sba",
        "franchise",
        "franchises",
        "loan default",
        "loan defaults",
        "failed loans",
        "charged off",
    ),
    steps=[
        Step("ingest", "Download the files that are new", ingest, [SOURCE], [BRONZE]),
        Step("refine", "Check each loan, set bad ones aside", refine, [BRONZE], [SILVER, REJECTS]),
        Step("build_gold", "Build lenders, industries, loans and their figures", build_gold, [SILVER], list(GOLD)),
    ],
)
