"""Trading activity medallion pipeline: orders, cancels, trades and hidden trades of each US stock and exchange-traded
fund by day, from the SEC → Bronze → Silver → Gold (ADR-0154).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_trading.activity_raw``        rows of the SEC's quarterly files as delivered, as text (append-only)
* ``brz_trading.symbols_raw``         the company behind each ticker symbol, as delivered (append-only)
* ``slv_trading.security_days``       each stock and fund on each day, with all volumes in shares
* ``slv_trading.rejects``             rows that were set aside, with the reason
* ``gld_trading.dim_security``        every stock and fund, with its first and last day
* ``gld_trading.fct_security_month``  its trading by month; joins on ``ticker``
* ``gld_trading.fct_market_day``      all stocks and all funds together, by day

The SEC counts orders and trades from 9:35 to 16:00 at the exchanges. Trades away from an exchange are not in it.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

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
from pyiceberg.types import DateType, DoubleType, IntegerType, LongType, StringType

from . import source
from . import trading_source as files
from .pipeline import _META, WATERMARK, Column, _schema, _t, _with_meta
from .rules import MARKET_DAY_CONTRACT, SECURITY_CONTRACT, SECURITY_MONTH_CONTRACT
from .trading_sql import COUNTS, DAY_SQL, MARKET_SQL, MONTH_SQL, SECURITY_SQL

CREDIT = "Source: US Securities and Exchange Commission (MIDAS). Public domain"
SOURCE = "sec:market-structure"
BRONZE = "brz_trading.activity_raw"
SYMBOLS = "brz_trading.symbols_raw"
DAYS = "slv_trading.security_days"
REJECTS = "slv_trading.rejects"
DIM_SECURITY = "gld_trading.dim_security"
FACT_MONTH = "gld_trading.fct_security_month"
FACT_DAY = "gld_trading.fct_market_day"
FIRST_YEAR = 2012
MAX_QUARTERS = 80
LATE = 3  # so many quarters can pass before the SEC publishes one

_QUARTER: Column = ("quarter", StringType(), "Quarter of the file, such as 2026-Q3")
_TICKER: Column = ("ticker", StringType(), "Ticker symbol. An exchange can give an old one to another company")
_KIND: Column = ("kind", StringType(), "Stock or Fund (traded at an exchange, such as an ETF)")
BRONZE_SCHEMA = _schema(
    [
        _QUARTER,
        ("file_digest", StringType(), "SHA-256 of the file"),
        ("unit", StringType(), "How many shares one of a volume is"),
        *[(c, StringType(), "As delivered") for c in files.COLUMNS],
        ("_source", StringType(), CREDIT),
        *_META,
    ]
)
SYMBOLS_SCHEMA = _schema(
    [
        ("cik", StringType(), "Number of the company at the SEC, as delivered"),
        ("name", StringType(), "As delivered"),
        ("ticker", StringType(), "As delivered"),
        ("exchange", StringType(), "As delivered"),
        ("_source", StringType(), CREDIT),
        *_META,
    ]
)
_COUNTED: list[Column] = [(name, DoubleType(), what) for name, (_, what) in COUNTS.items()]
DAY_SCHEMA = _schema(
    [
        _TICKER,
        ("trade_date", DateType(), "Trading day"),
        _KIND,
        _QUARTER,
        ("size_rank", IntegerType(), "Market value: 1 is the smallest, up to 10 for stocks and 4 for funds"),
        ("turnover_rank", IntegerType(), "Shares traded against all shares: 1 is the lowest"),
        ("volatility_rank", IntegerType(), "How much the price moves within a day: 1 is the calmest"),
        ("price_rank", IntegerType(), "Price of a share: 1 is the lowest"),
        *_COUNTED,
        *_META,
    ],
    key=2,
)
REJECTS_SCHEMA = _schema(
    [
        _QUARTER,
        ("record", StringType(), "The row as delivered, as JSON"),
        ("reason", StringType(), "Why it was set aside"),
        *_META,
    ]
)
SECURITY_SCHEMA = _schema(
    [
        ("ticker", StringType(), "Ticker symbol that fct_security_month joins to, such as NVDA"),
        ("name", StringType(), "Company or fund, such as NVIDIA CORP. Empty for old symbols and many funds"),
        _KIND,
        ("exchange", StringType(), "Exchange where it is listed, such as Nasdaq or NYSE"),
        ("company_id", StringType(), "Number of the company at the SEC (CIK): joins to gld_filings.dim_company"),
        ("first_day", DateType(), "First loaded trading day"),
        ("last_day", DateType(), "Last loaded trading day. Long before the others: no longer traded"),
        ("days", LongType(), "Loaded trading days"),
        (
            "size_rank",
            IntegerType(),
            "Newest market value rank: 1 is the smallest, 10 the largest of stocks (4: funds)",
        ),
    ],
    key=1,
)
_RATIOS: list[Column] = [
    ("cancels_per_trade", DoubleType(), "Orders cancelled for each visible trade. High: fast computer trading"),
    ("traded_of_ordered_pct", DoubleType(), "Shares traded of all shares ordered, in percent"),
    ("hidden_trades_pct", DoubleType(), "Trades with a hidden order, in percent of trades. Exchanges that tell it"),
    ("hidden_shares_pct", DoubleType(), "Shares traded with a hidden order, in percent. Exchanges that tell it"),
    ("odd_lot_trades_pct", DoubleType(), "Trades of fewer shares than a round lot, in percent of trades"),
    ("shares_per_trade", DoubleType(), "Average size of a trade, in shares"),
]
MONTH_SCHEMA = _schema(
    [
        ("ticker", StringType(), "Which stock or fund: joins to dim_security"),
        ("month_end", DateType(), "Last day of the month"),
        ("days", LongType(), "Trading days in the month"),
        ("shares_traded", DoubleType(), "Shares traded at the exchanges in the month"),
        ("shares_traded_per_day", DoubleType(), "Average of a day. Use it to compare months"),
        ("trades", DoubleType(), "Trades in the month"),
        ("cancels", DoubleType(), "Orders cancelled in the month, all or a part"),
        *_RATIOS,
        ("change_1m_pct", DoubleType(), "Change of shares_traded_per_day since the month before, in percent"),
        ("change_1y_pct", DoubleType(), "Change of shares_traded_per_day since a year before, in percent"),
    ],
    key=2,
)
MARKET_SCHEMA = _schema(
    [
        ("trade_date", DateType(), "Trading day"),
        ("kind", StringType(), "Stock or Fund. The two are apart: add them for the whole market"),
        ("securities", LongType(), "How many stocks or funds"),
        ("shares_traded", DoubleType(), "Shares traded at the exchanges"),
        ("trades", DoubleType(), "Trades"),
        ("cancels", DoubleType(), "Orders cancelled, all or a part"),
        *_RATIOS,
    ],
    key=2,
)


def name(quarter: files.Quarter) -> str:
    return "{}-Q{}".format(*quarter)


def current(today: dt.date | None = None) -> files.Quarter:
    day = today or dt.datetime.now(dt.UTC).date()
    return day.year, (day.month + 2) // 3


def last_quarter(p: dict[str, Any]) -> files.Quarter:
    if p.get("end_year") is None:
        return current()
    return min((int(p["end_year"]), 4), current())


def check(p: dict[str, Any]) -> None:
    if not 1 <= int(p["quarters"]) <= MAX_QUARTERS:
        raise ValueError(f"quarters must be from 1 to {MAX_QUARTERS}")
    if p.get("end_year") is not None and not FIRST_YEAR <= int(p["end_year"]) <= current()[0]:
        raise ValueError(f"end_year must be from {FIRST_YEAR} to {current()[0]}")
    source.headers(get_settings().sec_contact)


# ---------------------------------------------------------------------------------------------- steps
def ingest(ctx: StepContext) -> StepOutcome:
    s, wanted = get_settings(), int(ctx.params["quarters"])
    ensure_namespace(ctx.catalog, "brz_trading", {"comment": f"Bronze: trading activity as delivered. {CREDIT}"})
    tbl = ensure_table(ctx.catalog, BRONZE, BRONZE_SCHEMA, properties={"comment": f"As delivered. {CREDIT}"})
    known = set(ctx.sql(f"SELECT DISTINCT file_digest FROM {_t(BRONZE)}")["file_digest"].to_pylist())
    quarter, found, missing, rows = last_quarter(ctx.params), [], 0, 0
    with client(headers=source.headers(s.sec_contact)) as http:
        while len(found) < wanted and quarter >= (FIRST_YEAR, 1):
            edition = files.fetch(http, s.sec_files_url, quarter)
            if edition is None:
                missing += 1
                if found or missing > LATE:
                    break  # the files before the first one that is missing are older ones, or the SEC moved them
            else:
                found.append(name(quarter))
                if edition.digest in known:
                    ctx.log(f"{found[-1]} is loaded already")
                else:
                    n = edition.rows.num_rows
                    ctx.log(f"{found[-1]}: {n} rows")
                    data = edition.rows.append_column("quarter", pa.repeat(found[-1], n)).append_column(
                        "file_digest", pa.repeat(edition.digest, n)
                    )
                    tbl.append(
                        conform(_with_meta(ctx, data, SOURCE), tbl), snapshot_properties={"olh.run_id": ctx.run_id}
                    )
                    rows += n
            quarter = files.before(quarter)
        companies = pa.Table.from_pylist(files.names(http, s.sec_files_url))
    if not ctx.quality(BRONZE, "the SEC has files for these quarters", bool(found), len(found), "> 0"):
        raise DataQualityError(f"{files.WHAT} has no file for the {LATE + 1} quarters up to {last_quarter(ctx.params)}")
    symbols = ensure_table(ctx.catalog, SYMBOLS, SYMBOLS_SCHEMA, properties={"comment": f"As delivered. {CREDIT}"})
    if not ctx.quality(SYMBOLS, "the SEC has a list of symbols", companies.num_rows > 0, companies.num_rows, "> 0"):
        raise DataQualityError(f"{files.WHAT}: the list of ticker symbols is empty")
    symbols.append(conform(_with_meta(ctx, companies, SOURCE), symbols), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SOURCE], [BRONZE, SYMBOLS])
    return StepOutcome(rows_in=rows, rows_out=rows, message=f"{found[-1]} to {found[0]}, {rows} new rows")


def refine(ctx: StepContext) -> StepOutcome:
    """Check the new files of Bronze. A quarter that was published again replaces what was there."""
    ensure_namespace(ctx.catalog, "slv_trading", {"comment": f"Silver: checked trading activity. {CREDIT}"})
    days, rejects = (
        ensure_table(ctx.catalog, ident, schema, properties={"comment": f"{what}. {CREDIT}"})
        for ident, schema, what in (
            (DAYS, DAY_SCHEMA, "Orders and trades of each US stock and exchange-traded fund by day"),
            (REJECTS, REJECTS_SCHEMA, "Rows that were set aside"),
        )
    )
    wm = days.properties.get(WATERMARK)
    since = f"_ingested_at > TIMESTAMPTZ '{wm}'" if wm else "true"
    new = ctx.sql(
        f"SELECT quarter, arg_max(file_digest, _ingested_at) AS digest, max(_ingested_at) AS at FROM {_t(BRONZE)} "
        f"WHERE {since} GROUP BY quarter ORDER BY quarter"
    )
    if new.num_rows == 0:
        return StepOutcome(rows_in=0, rows_out=0, message="no new files")
    total = good_rows = 0
    # One quarter at a time: the whole history has far more than ten million rows.
    for quarter, digest in zip(new["quarter"].to_pylist(), new["digest"].to_pylist(), strict=True):
        raw = f"(SELECT * FROM {_t(BRONZE)} WHERE quarter = '{quarter}' AND file_digest = '{digest}' AND {since})"
        checked = ctx.sql(DAY_SQL.format(raw=raw))
        good = checked.filter(pc.is_null(checked["reason"]))
        bad = checked.filter(pc.is_valid(checked["reason"]))
        rate = bad.num_rows / max(checked.num_rows, 1)
        ok = good.num_rows > 0 and rate < 0.05
        if not ctx.quality(DAYS, f"{quarter}: less than 5% of the rows set aside", ok, f"{rate:.3%}", "< 5%"):
            raise DataQualityError(f"{bad.num_rows} of {checked.num_rows} rows of {quarter} broke a rule")
        if bad.num_rows:
            rejects.append(conform(bad, rejects), snapshot_properties={"olh.run_id": ctx.run_id})
            ctx.log(f"Set {bad.num_rows} rows of {quarter} aside in {REJECTS}", "WARN")
        days.overwrite(
            conform(good, days),
            overwrite_filter=In("quarter", {quarter}),
            snapshot_properties={"olh.run_id": ctx.run_id},
        )
        total, good_rows = total + checked.num_rows, good_rows + good.num_rows
    # Last: a run that fails before this reads the same Bronze rows again.
    set_properties(ctx.catalog.load_table(DAYS), **{WATERMARK: pc.max(new["at"]).as_py().isoformat()})
    ctx.lineage([BRONZE], [DAYS, REJECTS])
    return StepOutcome(rows_in=total, rows_out=good_rows, message=f"{good_rows} rows of {new.num_rows} quarters")


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_trading", {"comment": f"Gold: trading of US stocks and funds. {CREDIT}"})
    where = "At the exchanges from 9:35 to 16:00, without trades away from them"
    targets = [
        ensure_table(ctx.catalog, ident, schema, properties={"comment": f"{what}. {CREDIT}"})
        for ident, schema, what in (
            (
                DIM_SECURITY,
                SECURITY_SCHEMA,
                "US stocks and exchange-traded funds by ticker symbol, with the name of the company",
            ),
            (
                FACT_MONTH,
                MONTH_SCHEMA,
                "Trading of each US stock and fund by month: shares traded, trades, cancelled orders and hidden "
                f"trades. Join dim_security on ticker. {where}",
            ),
            (FACT_DAY, MARKET_SCHEMA, f"Trading of all US stocks and of all funds together by day. {where}"),
        )
    ]
    built = [ctx.sql(sql.format(days=_t(DAYS), symbols=_t(SYMBOLS))) for sql in (SECURITY_SQL, MONTH_SQL, MARKET_SQL)]
    contracts = (SECURITY_CONTRACT, SECURITY_MONTH_CONTRACT, MARKET_DAY_CONTRACT)
    for ident, contract, data in zip((DIM_SECURITY, FACT_MONTH, FACT_DAY), contracts, built, strict=True):
        validate(ctx, ident, contract, data)
    # Only after every check: a run that fails leaves Gold as it was. The dimension goes first.
    for tbl, data in zip(targets, built, strict=True):
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([DAYS, SYMBOLS], [DIM_SECURITY, FACT_MONTH, FACT_DAY])
    securities, months, by_day = built
    return StepOutcome(
        rows_in=pc.sum(securities["days"]).as_py(),
        rows_out=months.num_rows,
        snapshot_id=ctx.catalog.load_table(FACT_MONTH).current_snapshot().snapshot_id,
        message=f"{securities.num_rows} stocks and funds, newest day {pc.max(by_day['trade_date']).as_py()}",
    )


pipeline = Pipeline(
    name="trading_medallion",
    title="US stock trading activity: Bronze → Silver → Gold",
    description="Loads how each US stock and exchange-traded fund was traded on each day since 2012, from the SEC: "
    "shares and trades, cancelled orders, hidden orders and small trades. Builds a dimension of stocks and funds, "
    "months of each of them and days of the whole market in Gold. It has no prices. The SEC wants to know who asks: "
    "set OLH_SEC_CONTACT first.",
    domain="filings",
    example="Which ten US stocks had the most shares traded in the newest month?",
    refresh=Refresh("50 7 * * 2", params={"quarters": 2, "end_year": None}),
    joins=(Join(FACT_MONTH, DIM_SECURITY, "ticker"), Join(DIM_SECURITY, "gld_filings.dim_company", "company_id")),
    topics=(
        "trading activity",
        "trading volume",
        "shares traded",
        "most traded",
        "traded stock",
        "exchange traded fund",
        "cancelled order",
        "hidden trade",
        "odd lot",
        "market structure",
        "high frequency",
    ),
    params=[
        Param("quarters", "integer", 8, "How many quarters to load, up to the last one. Since 2012: 60"),
        Param("end_year", "integer", None, "Last year to load, from 2012. Empty: up to the newest file"),
    ],
    steps=[
        Step("ingest", "Download the files of the quarters and append new ones", ingest, [SOURCE], [BRONZE, SYMBOLS]),
        Step("refine", "Check each row, set bad ones aside", refine, [BRONZE], [DAYS, REJECTS]),
        Step(
            "build_gold",
            "Build the stocks and funds, their months and the days of the market",
            build_gold,
            [DAYS, SYMBOLS],
            [DIM_SECURITY, FACT_MONTH, FACT_DAY],
        ),
    ],
    validate=check,
)
