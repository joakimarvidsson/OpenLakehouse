"""Private offerings medallion pipeline: who raises money without a public offering in the USA, from the SEC → Bronze →
Silver → Gold (ADR-0196).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_offerings.reports_raw``, ``issuers_raw``, ``offerings_raw``  the SEC's quarterly files as delivered
* ``slv_offerings.notices``           each notice with the company and what it sold so far
* ``slv_offerings.rejects``           rows that were set aside, with the reason
* ``gld_offerings.dim_issuer``        every company or fund that raised money, with city, state and country
* ``gld_offerings.dim_industry``      the industries of the form with their sector
* ``gld_offerings.fct_notice``        each notice, with what it adds to the earlier ones
* ``gld_offerings.fct_offering``      each offering as its newest notice has it
* ``gld_offerings.fct_month``         offerings and money by month and industry
* ``gld_offerings.fct_state_month``   the same by state

The people behind an offering, streets and telephone numbers are in the files, but are not loaded.
"""

from __future__ import annotations

import datetime as dt
import tempfile
from pathlib import Path
from typing import Any

import duckdb
import pyarrow as pa
import pyarrow.compute as pc
from openlakehouse.config import get_settings
from openlakehouse.lakehouse.tables import conform, ensure_namespace, ensure_table, set_properties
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
from openlakehouse.pipelines.download import client
from openlakehouse.quality import validate
from pyiceberg.expressions import In
from pyiceberg.types import BooleanType, DateType, DoubleType, IntegerType, LongType, StringType

from . import offerings_source as files
from . import source
from .holders import _places
from .offerings_sql import (
    FACT_SQL,
    INDUSTRY_SQL,
    ISSUER_SQL,
    MONTH_SQL,
    OFFERING_SQL,
    REPORT_SQL,
    STATE_MONTH_SQL,
)
from .pipeline import _META, WATERMARK, Column, _schema, _t, _with_meta
from .rules import (
    INDUSTRY_CONTRACT,
    ISSUER_CONTRACT,
    NOTICE_CONTRACT,
    OFFERING_CONTRACT,
    OFFERING_MONTH_CONTRACT,
    OFFERING_STATE_MONTH_CONTRACT,
)

CREDIT = "Source: US Securities and Exchange Commission (Form D). Public domain"
SOURCE = "sec:form-d"
REPORTS, ISSUERS, RAW = (f"brz_offerings.{n}_raw" for n in ("reports", "issuers", "offerings"))
NOTICES = "slv_offerings.notices"
REJECTS = "slv_offerings.rejects"
DIM_ISSUER, DIM_INDUSTRY = "gld_offerings.dim_issuer", "gld_offerings.dim_industry"
FACT, OFFERING, MONTH, STATE_MONTH = (f"gld_offerings.fct_{n}" for n in ("notice", "offering", "month", "state_month"))
MAX_QUARTERS = 120
_BRONZE = {"FORMDSUBMISSION": REPORTS, "ISSUERS": ISSUERS, "OFFERING": RAW}

_QUARTER: Column = ("quarter", StringType(), "Quarter in which the notice came, such as 2026q3")
_NOTICE: Column = ("accession", StringType(), "Number of the notice at the SEC")
_OFFERING: Column = ("offering_id", StringType(), "Number of the offering at the SEC. All its notices have the same")
_FILED: Column = ("filed_on", DateType(), "Day of the notice")
_COMPANY: Column = ("company_id", StringType(), "Number of the company or fund at the SEC (CIK): joins to dim_issuer")
_NAME: Column = ("company", StringType(), "Company or fund that raises the money")
_CITY: Column = ("city", StringType(), "City of its office, as written")
_WHO: Column = ("who", StringType(), "Companies or Funds. Funds collect money to invest it, so never add up the two")
_INDUSTRY: Column = ("industry", StringType(), "Industry, as the form names it. Joins to dim_industry")
_SECTOR: Column = ("sector", StringType(), "Group of industries, such as Technology, Health care, Real estate or Funds")
_PLACE: list[Column] = [
    ("state_code", StringType(), "US state of the office, such as CA"),
    ("state", StringType(), "US state or province of Canada, such as California"),
    ("region", StringType(), "Region of the US Census Bureau: Northeast, Midwest, South or West"),
]
_COUNTRY: Column = ("country", StringType(), "Country of the office")
_FUND: Column = (
    "fund_kind",
    StringType(),
    "Of a fund: Venture Capital, Private Equity, Hedge or Other Investment Fund",
)
_RULE: Column = ("rule", StringType(), "506(b): no advertising. 506(c): may advertise. 504: up to 10 million dollars")
_AMOUNTS: list[Column] = [
    ("offered_usd", DoubleType(), "What it wants to raise, in US dollars. Empty: no limit"),
    ("sold_usd", DoubleType(), "Sold since the start of the offering. Never add up the notices of one offering"),
]
_ADDED: Column = (
    "raised_usd",
    DoubleType(),
    "What is new since the earlier notices, for sums. Empty if that is not known or the amount is doubtful",
)
_MORE: list[Column] = [
    ("investors", LongType(), "Investors so far"),
    ("minimum_usd", DoubleType(), "Smallest amount that an investor can put in"),
    ("commissions_usd", DoubleType(), "Paid to those who sell it"),
    ("revenue", StringType(), "Yearly revenue of the company, as a range. Most do not say"),
    ("legal_form", StringType(), "Such as Corporation or Limited Partnership"),
    ("founded_year", IntegerType(), "Year when it was founded. Only asked if less than five years ago"),
]
_SECURITIES: Column = ("securities", StringType(), "What is sold: Shares, Debt, Options, Fund, or several")
_FIRST: Column = ("first_sale_on", DateType(), "Day of the first sale. Empty: nothing sold yet")
_AMENDS: Column = ("is_amendment", BooleanType(), "A later notice of an offering, which corrects or continues it")
_MERGER: Column = ("is_merger", BooleanType(), "Paid for a merger or purchase of a company, so no new money")
_FLAGS: list[Column] = [
    ("is_doubtful", BooleanType(), "The amount cannot be right, such as ten times that of the next notice"),
    ("is_repeat", BooleanType(), "Another fund of the family reported the same large amount. Not for sums"),
]


def _raw(table: str) -> Any:
    return _schema(
        [
            _QUARTER,
            *[(c.lower(), StringType(), "As delivered") for c in files.TABLES[table]],
            ("_source", StringType(), CREDIT),
            *_META,
        ]
    )


NOTICES_SCHEMA = _schema(
    [
        _NOTICE,
        _QUARTER,
        _OFFERING,
        _FILED,
        _AMENDS,
        _COMPANY,
        _NAME,
        _CITY,
        ("place", StringType(), "The SEC's code of the state or country"),
        _INDUSTRY,
        _FUND,
        _RULE,
        _FIRST,
        _SECURITIES,
        _MERGER,
        *_AMOUNTS,
        *_MORE,
        *_META,
    ],
    key=1,
)
REJECTS_SCHEMA = _schema(
    [
        _QUARTER,
        ("record", StringType(), "What the notice says, as JSON"),
        ("reason", StringType(), "Why it was set aside"),
        *_META,
    ]
)
ISSUER_SCHEMA = _schema(
    [
        ("company_id", StringType(), "Number of the company or fund at the SEC (CIK)"),
        ("name", StringType(), "Company or fund, as the newest notice has it"),
        _WHO,
        _INDUSTRY,
        _CITY,
        *_PLACE,
        _COUNTRY,
        ("legal_form", StringType(), "Such as Corporation or Limited Partnership"),
        ("founded_year", IntegerType(), "Year when it was founded. Only asked if less than five years ago"),
        ("offerings", LongType(), "Offerings in the loaded quarters"),
        ("raised_usd", DoubleType(), "Raised in the loaded quarters, in US dollars, where it is known"),
        ("last_filed_on", DateType(), "Day of the newest notice"),
    ],
    key=1,
)
INDUSTRY_SCHEMA = _schema(
    [("industry", StringType(), "Industry, as the form names it"), _SECTOR, _WHO],
    key=1,
)
_WHAT: list[Column] = [
    _COMPANY,
    _NAME,
    _CITY,
    *_PLACE,
    _COUNTRY,
    _WHO,
    _SECTOR,
    _INDUSTRY,
    _FUND,
    _RULE,
    _SECURITIES,
    _FIRST,
    *_AMOUNTS,
]
FACT_SCHEMA = _schema(
    [_NOTICE, _OFFERING, _FILED, *_WHAT, _ADDED, *_MORE, _AMENDS, _MERGER, *_FLAGS],
    key=1,
)
OFFERING_SCHEMA = _schema(
    [
        _OFFERING,
        ("first_filed_on", DateType(), "Day of the first loaded notice"),
        ("last_filed_on", DateType(), "Day of the newest notice"),
        ("notices", LongType(), "Notices in the loaded quarters"),
        *_WHAT,
        ("raised_usd", DoubleType(), "Raised in the loaded quarters. Empty if the first notice is not loaded"),
        *_MORE,
        _MERGER,
        *_FLAGS,
    ],
    key=1,
)
_MONTH: Column = ("month_end", DateType(), "Last day of the month of the notices")
_SUMS: list[Column] = [
    ("new_offerings", LongType(), "Offerings with their first notice in this month"),
    ("notices", LongType(), "All notices, later ones of older offerings included"),
    ("issuers", LongType(), "Companies or funds with a notice"),
    (
        "raised_usd",
        DoubleType(),
        "Raised by new offerings until their first notice, in US dollars, without mergers and repeated amounts",
    ),
    (
        "added_later_usd",
        DoubleType(),
        "Added by later notices. Do not compare months: it is known for more of them the more quarters are loaded",
    ),
    ("notices_without_amount", LongType(), "Notices whose new money is not known"),
]
MONTH_SCHEMA = _schema([_MONTH, _INDUSTRY, _SECTOR, _WHO, *_SUMS], key=2)
STATE_MONTH_SCHEMA = _schema([_MONTH, _PLACE[0], _WHO, *_PLACE[1:], *_SUMS], key=3)


def check(p: dict[str, Any]) -> None:
    if not 1 <= int(p["quarters"]) <= MAX_QUARTERS:
        raise ValueError(f"quarters must be from 1 to {MAX_QUARTERS}")
    this_year = dt.datetime.now(dt.UTC).year
    if p.get("end_year") is not None and not files.FIRST_YEAR <= int(p["end_year"]) <= this_year:
        raise ValueError(f"end_year must be from {files.FIRST_YEAR} to {this_year}")
    source.headers(get_settings().sec_contact)


# ---------------------------------------------------------------------------------------------- steps
def ingest(ctx: StepContext) -> StepOutcome:
    s, wanted, last = get_settings(), int(ctx.params["quarters"]), ctx.params.get("end_year")
    ensure_namespace(ctx.catalog, "brz_offerings", {"comment": f"Bronze: private offerings as delivered. {CREDIT}"})
    tables = {
        name: ensure_table(ctx.catalog, ident, _raw(name), properties={"comment": f"As delivered. {CREDIT}"})
        for name, ident in _BRONZE.items()
    }
    # The notices are written last, so a quarter that is there is complete.
    known = set(ctx.sql(f"SELECT DISTINCT quarter FROM {_t(REPORTS)}")["quarter"].to_pylist())
    rows = 0
    with client(headers=source.headers(s.sec_contact)) as http, tempfile.TemporaryDirectory() as folder:
        there = [f for f in files.listed(http, s.sec_files_url) if last is None or f.until.year <= int(last)][:wanted]
        if not ctx.quality(REPORTS, "the SEC has files for these quarters", bool(there), len(there), "> 0"):
            raise DataQualityError(f"{files.WHAT} has no file up to {last}")
        for file in there:
            if file.name in known:
                ctx.log(f"{file.name} is loaded already")
                continue
            path = Path(folder) / "file.zip"
            files.download(http, file, path)
            for name in ("ISSUERS", "OFFERING", "FORMDSUBMISSION"):
                data = pa.concat_tables(files.read(path, name))
                data = data.append_column("quarter", pa.repeat(file.name, data.num_rows))
                tables[name].append(
                    conform(_with_meta(ctx, data, SOURCE), tables[name]),
                    snapshot_properties={"olh.run_id": ctx.run_id},
                )
            path.unlink()
            ctx.log(f"{file.name}: {data.num_rows} notices")
            rows += data.num_rows
    ctx.lineage([SOURCE], [REPORTS, ISSUERS, RAW])
    return StepOutcome(rows_in=rows, rows_out=rows, message=f"{there[-1].name} to {there[0].name}, {rows} new notices")


def refine(ctx: StepContext) -> StepOutcome:
    """Put the company and the amounts beside each notice of the new quarters, and set bad rows aside."""
    ensure_namespace(ctx.catalog, "slv_offerings", {"comment": f"Silver: checked private offerings. {CREDIT}"})
    notices, rejects = (
        ensure_table(ctx.catalog, ident, schema, properties={"comment": f"{what}. {CREDIT}"})
        for ident, schema, what in (
            (NOTICES, NOTICES_SCHEMA, "Each notice of a private offering. Later ones repeat what earlier ones sold"),
            (REJECTS, REJECTS_SCHEMA, "Rows that were set aside"),
        )
    )
    wm = notices.properties.get(WATERMARK)
    since = f"WHERE _ingested_at > TIMESTAMPTZ '{wm}'" if wm else ""
    new = ctx.sql(f"SELECT quarter, max(_ingested_at) AS at FROM {_t(REPORTS)} {since} GROUP BY quarter ORDER BY 1")
    if new.num_rows == 0:
        return StepOutcome(rows_in=0, rows_out=0, message="no new files")
    total = kept = 0
    for quarter in new["quarter"].to_pylist():
        parts = {
            key: f"(SELECT * FROM {_t(ident)} WHERE quarter = '{quarter}')"
            for key, ident in (("reports", REPORTS), ("issuers", ISSUERS), ("offerings", RAW))
        }
        rows = ctx.sql(REPORT_SQL.format(**parts))
        good, bad = rows.filter(pc.is_null(rows["reason"])), rows.filter(pc.is_valid(rows["reason"]))
        rate = bad.num_rows / max(rows.num_rows, 1)
        ok = good.num_rows > 0 and rate < 0.05
        if not ctx.quality(NOTICES, f"{quarter}: less than 5% of the rows set aside", ok, f"{rate:.3%}", "< 5%"):
            raise DataQualityError(f"{bad.num_rows} of {rows.num_rows} notices of {quarter} broke a rule")
        for tbl, data in ((rejects, bad), (notices, good)):
            tbl.overwrite(
                conform(data, tbl),
                overwrite_filter=In("quarter", {quarter}),
                snapshot_properties={"olh.run_id": ctx.run_id},
            )
        ctx.log(f"{quarter}: {good.num_rows} notices, {bad.num_rows} set aside")
        total, kept = total + rows.num_rows, kept + good.num_rows
    # Last: a run that fails before this reads the same quarters again.
    set_properties(ctx.catalog.load_table(NOTICES), **{WATERMARK: pc.max(new["at"]).as_py().isoformat()})
    ctx.lineage([REPORTS, ISSUERS, RAW], [NOTICES, REJECTS])
    return StepOutcome(rows_in=total, rows_out=kept, message=f"{kept} notices of {new.num_rows} quarters")


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_offerings", {"comment": f"Gold: private offerings. {CREDIT}"})
    what = "Private offerings are shares, debt and stakes in funds sold in the USA without listing them (Form D)"
    con = duckdb.connect()
    con.register("reports", ctx.sql(f"SELECT * EXCLUDE (_batch_id, _ingested_at) FROM {_t(NOTICES)}"))
    for name, table in _places().items():
        con.register(name, table)
    con.register("industries", con.sql(INDUSTRY_SQL).to_arrow_table())
    con.register("fact", con.sql(FACT_SQL).to_arrow_table())
    built = {
        DIM_INDUSTRY: (INDUSTRY_SCHEMA, INDUSTRY_CONTRACT, "FROM industries", "Industries of Form D with their sector"),
        DIM_ISSUER: (
            ISSUER_SCHEMA,
            ISSUER_CONTRACT,
            ISSUER_SQL,
            f"Companies and funds that raised private money, with city, state and country. {what}",
        ),
        FACT: (
            FACT_SCHEMA,
            NOTICE_CONTRACT,
            "FROM fact",
            "Each notice of a private offering. sold_usd is the sum since the start; for sums use raised_usd with NOT "
            f"is_repeat AND NOT is_merger. Join dim_issuer on company_id and dim_industry on industry. {what}",
        ),
        OFFERING: (
            OFFERING_SCHEMA,
            OFFERING_CONTRACT,
            OFFERING_SQL,
            "One row for each private offering, as its newest notice has it: use it for the largest ones. "
            f"Join dim_issuer on company_id. {what}",
        ),
        MONTH: (
            MONTH_SCHEMA,
            OFFERING_MONTH_CONTRACT,
            MONTH_SQL,
            f"New private offerings and what they raised by month and industry. Join dim_industry on industry. {what}",
        ),
        STATE_MONTH: (
            STATE_MONTH_SCHEMA,
            OFFERING_STATE_MONTH_CONTRACT,
            STATE_MONTH_SQL,
            f"New private offerings and the money they raised by month and US state of the office. {what}",
        ),
    }
    data = {ident: con.sql(sql).to_arrow_table() for ident, (_, _, sql, _) in built.items()}
    for ident, (_, contract, _, _) in built.items():
        validate(ctx, ident, contract, data[ident])
    notices = data[FACT]
    doubtful = pc.sum(notices["is_doubtful"].cast(pa.int64())).as_py() / notices.num_rows
    ctx.quality(FACT, "few amounts are doubtful", doubtful < 0.01, f"{doubtful:.3%}", "< 1%", warn_only=True)
    # Only after every check: a run that fails leaves Gold as it was. The dimensions go first.
    for ident, (schema, _, _, about) in built.items():
        tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": f"{about}. {CREDIT}"})
        tbl.overwrite(conform(data[ident], tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([NOTICES], list(built))
    return StepOutcome(
        rows_in=notices.num_rows,
        rows_out=notices.num_rows,
        snapshot_id=ctx.catalog.load_table(FACT).current_snapshot().snapshot_id,
        message=f"{data[OFFERING].num_rows} offerings of {data[DIM_ISSUER].num_rows} companies and funds, "
        f"newest {pc.max(notices['filed_on']).as_py()}",
    )


pipeline = Pipeline(
    name="offerings_medallion",
    title="Private offerings: Bronze → Silver → Gold",
    description="Loads who raises money in the USA without a public offering, since 2008: startups, funds and real "
    "estate, from their notices on Form D to the SEC. Tells new money from what earlier notices of the same offering "
    "had already, keeps funds apart from companies, and leaves out the people named. Builds issuers with their place, "
    "industries, offerings, and months by industry and state in Gold. The SEC wants to know who asks: set "
    "OLH_SEC_CONTACT first.",
    domain="filings",
    example="In which industries did companies raise the most private money in the newest quarter?",
    refresh=Refresh("10 9 * * 3", params={"quarters": 2, "end_year": None}),
    joins=(
        Join(FACT, DIM_ISSUER, "company_id"),
        Join(FACT, DIM_INDUSTRY, "industry"),
        Join(OFFERING, DIM_ISSUER, "company_id"),
        Join(OFFERING, DIM_INDUSTRY, "industry"),
        Join(MONTH, DIM_INDUSTRY, "industry"),
    ),
    topics=(
        "private offering",
        "private placement",
        "form d",
        "regulation d",
        "venture capital",
        "private equity",
        "new hedge fund",
        "raised by hedge fund",
        "startup",
        "raise money",
        "raised money",
        "raised the most",
        "raises private",
        "fundraising",
        "fund raising",
        "private money",
    ),
    params=[
        Param("quarters", "integer", 8, "How many quarters to load, up to the last one. Since 2008: 75"),
        Param("end_year", "integer", None, "Last year to load, from 2008. Empty: up to the newest file"),
    ],
    steps=[
        Step("ingest", "Download the notices and append new ones", ingest, [SOURCE], [REPORTS, ISSUERS, RAW]),
        Step(
            "refine",
            "Put company and amounts beside each notice, set bad rows aside",
            refine,
            [REPORTS, ISSUERS, RAW],
            [NOTICES, REJECTS],
        ),
        Step(
            "build_gold",
            "Find the new money in each notice and add up months, industries and states",
            build_gold,
            [NOTICES],
            [DIM_INDUSTRY, DIM_ISSUER, FACT, OFFERING, MONTH, STATE_MONTH],
        ),
    ],
    validate=check,
)
