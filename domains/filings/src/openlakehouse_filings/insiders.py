"""Insider trades medallion pipeline: what directors, officers and large owners of US companies buy and sell of their
own company, from the SEC → Bronze → Silver → Gold (ADR-0195).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_insiders.reports_raw``, ``owners_raw``, ``trades_raw``   the SEC's quarterly files as delivered (append-only)
* ``slv_insiders.trades``            each reported trade with the company and the person
* ``slv_insiders.rejects``           rows that were set aside, with the reason
* ``gld_insiders.dim_company``       every company with such a trade
* ``gld_insiders.dim_insider``       every person or fund, with the newest role
* ``gld_insiders.dim_trade_kind``    what the SEC's codes mean, and which are at the market
* ``gld_insiders.fct_trade``         each trade that counts, with its value
* ``gld_insiders.fct_company_month`` bought and sold at the market by company and month
* ``gld_insiders.fct_market_month``  the same for all companies

Where a person lives is in the files, but is not loaded.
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
from pyiceberg.types import BooleanType, DateType, DoubleType, LongType, StringType

from . import insiders_source as files
from . import source
from .insiders_sql import (
    COMPANY_MONTH_SQL,
    COMPANY_SQL,
    EXPENSIVE,
    FACT_SQL,
    INSIDER_SQL,
    KIND_SQL,
    MARKET_MONTH_SQL,
    TRADE_SQL,
)
from .pipeline import _META, WATERMARK, Column, _schema, _t, _with_meta
from .rules import (
    INSIDER_COMPANY_CONTRACT,
    INSIDER_COMPANY_MONTH_CONTRACT,
    INSIDER_CONTRACT,
    INSIDER_MARKET_MONTH_CONTRACT,
    INSIDER_TRADE_CONTRACT,
    TRADE_KIND_CONTRACT,
)

CREDIT = "Source: US Securities and Exchange Commission (Forms 3, 4 and 5). Public domain"
SOURCE = "sec:insider-transactions"
REPORTS, OWNERS, RAW = (f"brz_insiders.{n}_raw" for n in ("reports", "owners", "trades"))
TRADES = "slv_insiders.trades"
REJECTS = "slv_insiders.rejects"
DIM_COMPANY, DIM_INSIDER, DIM_KIND = (f"gld_insiders.dim_{n}" for n in ("company", "insider", "trade_kind"))
FACT, COMPANY_MONTH, MARKET_MONTH = (f"gld_insiders.fct_{n}" for n in ("trade", "company_month", "market_month"))
MAX_QUARTERS = 120
_BRONZE = {"SUBMISSION": REPORTS, "REPORTINGOWNER": OWNERS, "NONDERIV_TRANS": RAW}

_QUARTER: Column = ("quarter", StringType(), "Quarter in which the report came, such as 2026q3")
_COMPANY: Column = ("company_id", StringType(), "Number of the company at the SEC (CIK): joins to dim_company")
_NAME: Column = ("company", StringType(), "Company, such as Apple Inc.")
_TICKER: Column = ("ticker", StringType(), "Ticker symbol, as the newest report has it")
_INSIDER: Column = ("insider_id", StringType(), "Number of the person or fund at the SEC: joins to dim_insider")
_PERSON: Column = ("insider", StringType(), "Person or fund, last name first, such as COOK TIMOTHY D")
_ROLE: Column = ("role", StringType(), "Officer, Director, Large owner (more than 10% of the shares) or Other")
_TITLE: Column = ("title", StringType(), "Title of an officer, as written, such as Chief Executive Officer")
_CODE: Column = ("code", StringType(), "The SEC's code: P is bought, S is sold. Joins to dim_trade_kind")


def _raw(table: str) -> Any:
    return _schema(
        [
            _QUARTER,
            *[(c.lower(), StringType(), "As delivered") for c in files.TABLES[table]],
            ("_source", StringType(), CREDIT),
            *_META,
        ]
    )


_TRADE: list[Column] = [
    ("trade_date", DateType(), "Day of the trade"),
    _COMPANY,
    _NAME,
    _TICKER,
    _INSIDER,
    _PERSON,
    _ROLE,
    _TITLE,
    _CODE,
]
_WHAT: list[Column] = [
    ("direction", StringType(), "In: got shares. Out: gave shares away"),
    ("security", StringType(), "Kind of share, as written, such as Common Stock"),
    ("shares", DoubleType(), "How many shares"),
    ("price_usd", DoubleType(), "Price of a share in US dollars, as written. Empty or 0 where none was paid"),
]
_PLANNED: Column = (
    "is_planned",
    BooleanType(),
    "By a plan made before (rule 10b5-1). Asked since April 2023, for the whole report",
)
TRADES_SCHEMA = _schema(
    [
        ("trade_id", StringType(), "Number of the report and of the trade in it"),
        _QUARTER,
        ("accession", StringType(), "Number of the report at the SEC"),
        ("filed_on", DateType(), "Day of the report"),
        ("is_amendment", BooleanType(), "The report corrects an earlier one"),
        *_TRADE,
        *_WHAT,
        ("shares_after", DoubleType(), "Shares of this kind held after the trade"),
        ("is_direct", BooleanType(), "Held by the person, not by a trust, a fund or a relative"),
        _PLANNED,
        ("is_late", BooleanType(), "Reported later than the law allows"),
        *_META,
    ],
    key=1,
)
REJECTS_SCHEMA = _schema(
    [
        _QUARTER,
        ("record", StringType(), "The row as delivered, as JSON"),
        ("reason", StringType(), "Why it was set aside"),
        *_META,
    ]
)
COMPANY_SCHEMA = _schema(
    [
        ("company_id", StringType(), "Number of the company at the SEC (CIK): joins to gld_filings.dim_company"),
        ("name", StringType(), "Company, as the newest report has it"),
        _TICKER,
        ("insiders", LongType(), "People and funds with a trade in the loaded quarters"),
        ("trades", LongType(), "Trades in the loaded quarters"),
        ("last_trade", DateType(), "Day of the newest trade"),
    ],
    key=1,
)
INSIDER_SCHEMA = _schema(
    [
        ("insider_id", StringType(), "Number of the person or fund at the SEC (CIK)"),
        ("name", StringType(), "Person or fund, last name first, such as COOK TIMOTHY D"),
        _ROLE,
        _TITLE,
        ("company", StringType(), "Company of the newest trade"),
        ("companies", LongType(), "Companies with a trade of this person"),
        ("trades", LongType(), "Trades in the loaded quarters"),
        ("first_trade", DateType(), "Day of the first loaded trade"),
        ("last_trade", DateType(), "Day of the newest trade"),
    ],
    key=1,
)
KIND_SCHEMA = _schema(
    [
        ("code", StringType(), "The SEC's code"),
        ("kind", StringType(), "Our name, such as Bought or Award"),
        ("meaning", StringType(), "What it is"),
        ("at_the_market", BooleanType(), "Bought or sold by choice at a price. The others are mostly pay and tax"),
    ],
    key=1,
)
FACT_SCHEMA = _schema(
    [
        ("trade_id", StringType(), "Number of the report and of the trade in it"),
        *_TRADE,
        ("kind", StringType(), "What the code means: Bought, Sold, Award, Exercise, Tax, Gift and others"),
        *_WHAT,
        ("value_usd", DoubleType(), "Shares times price. Empty without a price or where the price is doubtful"),
        ("shares_after", DoubleType(), "Shares of this kind held after the trade"),
        ("change_pct", DoubleType(), "The trade in percent of the shares held before. -100: sold all"),
        ("is_direct", BooleanType(), "Held by the person, not by a trust, a fund or a relative"),
        _PLANNED,
        ("is_late", BooleanType(), "Reported later than the law allows"),
        ("is_price_doubtful", BooleanType(), "Bought or sold at a price that cannot be right, such as a total"),
        (
            "is_repeat",
            BooleanType(),
            "The same purchase or sale, reported once more, often by another owner. Not for sums",
        ),
        ("filed_on", DateType(), "Day of the report"),
        ("days_to_report", LongType(), "Days from the trade to the report. The law allows two business days"),
        ("accession", StringType(), "Number of the report at the SEC"),
    ],
    key=1,
)
_WHO: Column = ("who", StringType(), "Directors and officers, or Large owners. Compare months of one of them")
_MONTH: Column = ("month_end", DateType(), "Last day of the month of the trades")
_SUMS: list[Column] = [
    ("buyers", LongType(), "People or funds that bought at the market"),
    ("sellers", LongType(), "People or funds that sold at the market"),
    ("bought_usd", DoubleType(), "Bought at the market, in US dollars"),
    ("sold_usd", DoubleType(), "Sold at the market, in US dollars"),
    ("sold_by_plan_usd", DoubleType(), "Of it by a plan made before. Known since April 2023"),
]
COMPANY_MONTH_SCHEMA = _schema(
    [
        _COMPANY,
        _MONTH,
        _WHO,
        _NAME,
        _TICKER,
        *_SUMS,
        ("net_usd", DoubleType(), "Bought less sold, in US dollars"),
    ],
    key=3,
)
MARKET_MONTH_SCHEMA = _schema(
    [
        _MONTH,
        _WHO,
        ("companies_bought", LongType(), "Companies where somebody bought"),
        ("companies_sold", LongType(), "Companies where somebody sold"),
        *_SUMS,
        ("buyers_pct", DoubleType(), "Buyers in percent of buyers and sellers. High after prices fell"),
    ],
    key=2,
)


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
    ensure_namespace(ctx.catalog, "brz_insiders", {"comment": f"Bronze: trades of insiders as delivered. {CREDIT}"})
    tables = {
        name: ensure_table(ctx.catalog, ident, _raw(name), properties={"comment": f"As delivered. {CREDIT}"})
        for name, ident in _BRONZE.items()
    }
    # The reports are written last, so a quarter that is there is complete.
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
            counts = {}
            for name in ("REPORTINGOWNER", "NONDERIV_TRANS", "SUBMISSION"):
                data = pa.concat_tables(files.read(path, name))
                counts[name] = data.num_rows
                data = data.append_column("quarter", pa.repeat(file.name, data.num_rows))
                tables[name].append(
                    conform(_with_meta(ctx, data, SOURCE), tables[name]),
                    snapshot_properties={"olh.run_id": ctx.run_id},
                )
            path.unlink()
            ctx.log(f"{file.name}: {counts['SUBMISSION']} reports with {counts['NONDERIV_TRANS']} trades")
            rows += counts["NONDERIV_TRANS"]
    ctx.lineage([SOURCE], [REPORTS, OWNERS, RAW])
    return StepOutcome(rows_in=rows, rows_out=rows, message=f"{there[-1].name} to {there[0].name}, {rows} new trades")


def refine(ctx: StepContext) -> StepOutcome:
    """Put the company and the person beside each trade of the new quarters, and set bad rows aside."""
    ensure_namespace(ctx.catalog, "slv_insiders", {"comment": f"Silver: checked trades of insiders. {CREDIT}"})
    trades, rejects = (
        ensure_table(ctx.catalog, ident, schema, properties={"comment": f"{what}. {CREDIT}"})
        for ident, schema, what in (
            (TRADES, TRADES_SCHEMA, "Each trade that an insider reported, with corrections beside what they correct"),
            (REJECTS, REJECTS_SCHEMA, "Rows that were set aside"),
        )
    )
    wm = trades.properties.get(WATERMARK)
    since = f"WHERE _ingested_at > TIMESTAMPTZ '{wm}'" if wm else ""
    new = ctx.sql(f"SELECT quarter, max(_ingested_at) AS at FROM {_t(REPORTS)} {since} GROUP BY quarter ORDER BY 1")
    if new.num_rows == 0:
        return StepOutcome(rows_in=0, rows_out=0, message="no new files")
    total = kept = 0
    for quarter in new["quarter"].to_pylist():
        parts = {
            key: f"(SELECT * FROM {_t(ident)} WHERE quarter = '{quarter}')"
            for key, ident in (("reports", REPORTS), ("owners", OWNERS), ("trades", RAW))
        }
        rows = ctx.sql(TRADE_SQL.format(**parts))
        good, bad = rows.filter(pc.is_null(rows["reason"])), rows.filter(pc.is_valid(rows["reason"]))
        rate = bad.num_rows / max(rows.num_rows, 1)
        ok = good.num_rows > 0 and rate < 0.05
        if not ctx.quality(TRADES, f"{quarter}: less than 5% of the rows set aside", ok, f"{rate:.3%}", "< 5%"):
            raise DataQualityError(f"{bad.num_rows} of {rows.num_rows} trades of {quarter} broke a rule")
        for tbl, data in ((rejects, bad), (trades, good)):
            tbl.overwrite(
                conform(data, tbl),
                overwrite_filter=In("quarter", {quarter}),
                snapshot_properties={"olh.run_id": ctx.run_id},
            )
        ctx.log(f"{quarter}: {good.num_rows} trades, {bad.num_rows} set aside")
        total, kept = total + rows.num_rows, kept + good.num_rows
    # Last: a run that fails before this reads the same quarters again.
    set_properties(ctx.catalog.load_table(TRADES), **{WATERMARK: pc.max(new["at"]).as_py().isoformat()})
    ctx.lineage([REPORTS, OWNERS, RAW], [TRADES, REJECTS])
    return StepOutcome(rows_in=total, rows_out=kept, message=f"{kept} trades of {new.num_rows} quarters")


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_insiders", {"comment": f"Gold: trades of insiders. {CREDIT}"})
    who = "Insiders are the directors, officers and large owners of a company"
    market = "Only what was bought and sold at the market, without pay, tax and gifts"
    con = duckdb.connect()
    con.register("fact", ctx.sql(FACT_SQL.format(trades=_t(TRADES), kinds=KIND_SQL, expensive=EXPENSIVE)))
    built = {
        DIM_KIND: (KIND_SCHEMA, TRADE_KIND_CONTRACT, KIND_SQL, "What the SEC's codes of trades of insiders mean"),
        DIM_COMPANY: (
            COMPANY_SCHEMA,
            INSIDER_COMPANY_CONTRACT,
            COMPANY_SQL,
            f"US listed companies with trades of insiders. {who}",
        ),
        DIM_INSIDER: (
            INSIDER_SCHEMA,
            INSIDER_CONTRACT,
            INSIDER_SQL,
            f"People and funds that traded shares of their own company, with the newest role. {who}",
        ),
        FACT: (
            FACT_SCHEMA,
            INSIDER_TRADE_CONTRACT,
            "FROM fact",
            "Each trade of an insider with shares of the own company. Kind Bought and Sold are at the market, by "
            "choice; the others are mostly pay and tax. For sums use NOT is_repeat. Join dim_company on company_id "
            f"and dim_insider on insider_id. {who}",
        ),
        COMPANY_MONTH: (
            COMPANY_MONTH_SCHEMA,
            INSIDER_COMPANY_MONTH_CONTRACT,
            COMPANY_MONTH_SQL,
            f"What insiders of each company bought and sold by month. {market}. Join dim_company on company_id",
        ),
        MARKET_MONTH: (
            MARKET_MONTH_SCHEMA,
            INSIDER_MARKET_MONTH_CONTRACT,
            MARKET_MONTH_SQL,
            f"What insiders of all US companies together bought and sold by month. {market}",
        ),
    }
    data = {ident: con.sql(sql).to_arrow_table() for ident, (_, _, sql, _) in built.items()}
    for ident, (_, contract, _, _) in built.items():
        validate(ctx, ident, contract, data[ident])
    trades = data[FACT]
    doubtful = pc.sum(trades["is_price_doubtful"].cast(pa.int64())).as_py() / trades.num_rows
    ctx.quality(FACT, "few prices are doubtful", doubtful < 0.01, f"{doubtful:.3%}", "< 1%", warn_only=True)
    # Only after every check: a run that fails leaves Gold as it was. The dimensions go first.
    for ident, (schema, _, _, what) in built.items():
        tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": f"{what}. {CREDIT}"})
        tbl.overwrite(conform(data[ident], tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([TRADES], list(built))
    return StepOutcome(
        rows_in=trades.num_rows,
        rows_out=trades.num_rows,
        snapshot_id=ctx.catalog.load_table(FACT).current_snapshot().snapshot_id,
        message=f"{trades.num_rows} trades of {data[DIM_INSIDER].num_rows} insiders at "
        f"{data[DIM_COMPANY].num_rows} companies, newest {pc.max(trades['trade_date']).as_py()}",
    )


pipeline = Pipeline(
    name="insiders_medallion",
    title="Insider trades: Bronze → Silver → Gold",
    description="Loads what directors, officers and large owners of US companies buy and sell of their own company, "
    "since 2006, from their reports on Forms 4 and 5 to the SEC. Tells purchases and sales at the market from pay, tax "
    "and gifts, lets corrections replace what they correct, and leaves out where people live. Builds companies, "
    "insiders, each trade and months in Gold. The SEC wants to know who asks: set OLH_SEC_CONTACT first.",
    domain="filings",
    example="Which ten companies had the most insiders buying shares at the market in the newest month?",
    refresh=Refresh("10 9 * * 2", params={"quarters": 2, "end_year": None}),
    joins=(
        Join(FACT, DIM_COMPANY, "company_id"),
        Join(FACT, DIM_INSIDER, "insider_id"),
        Join(FACT, DIM_KIND, "code"),
        Join(COMPANY_MONTH, DIM_COMPANY, "company_id"),
        Join(DIM_COMPANY, "gld_filings.dim_company", "company_id"),
    ),
    topics=(
        "insider",
        "form 4",
        "director bought",
        "director sold",
        "officer bought",
        "officer sold",
        "ceo bought",
        "ceo buy",
        "ceo sold",
        "ceo sell",
        "executive sold",
        "executive bought",
        "own company",
        "10b5-1",
    ),
    params=[
        Param("quarters", "integer", 8, "How many quarters to load, up to the last one. Since 2006: 83"),
        Param("end_year", "integer", None, "Last year to load, from 2006. Empty: up to the newest file"),
    ],
    steps=[
        Step("ingest", "Download the reports and append new ones", ingest, [SOURCE], [REPORTS, OWNERS, RAW]),
        Step(
            "refine",
            "Put company and person beside each trade, set bad rows aside",
            refine,
            [REPORTS, OWNERS, RAW],
            [TRADES, REJECTS],
        ),
        Step(
            "build_gold",
            "Apply corrections, value the trades and add up the months",
            build_gold,
            [TRADES],
            [DIM_KIND, DIM_COMPANY, DIM_INSIDER, FACT, COMPANY_MONTH, MARKET_MONTH],
        ),
    ],
    validate=check,
)
