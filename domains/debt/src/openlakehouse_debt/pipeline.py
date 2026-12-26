"""Debt medallion pipeline: what the US government owes, from the US Treasury → Bronze → Silver → Gold (ADR-0127).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_debt.records_raw``         rows of the Treasury's five tables as delivered (append-only)
* ``slv_debt.days``                the debt of each working day
* ``slv_debt.securities``          the debt at the end of a month for each kind of security
* ``slv_debt.rates``               the average interest on each kind of security
* ``slv_debt.interest``            the interest of each month, by kind of expense (ADR-0131)
* ``slv_debt.auctions``          every auction of new debt with a result (ADR-0147)
* ``slv_debt.rejects``             rows that were set aside, with the reason
* ``gld_debt.dim_security``        every kind of security
* ``gld_debt.fct_debt_day``        the debt by day, with changes
* ``gld_debt.fct_security_month``  the debt by month and security, with its interest; joins on ``security_key``
* ``gld_debt.fct_interest_month``  the interest of each month and of twelve months
* ``gld_debt.fct_auction``         what each auction sold, at which yield and to whom; joins on ``security_key``
"""

from __future__ import annotations

import datetime as dt
import json
from typing import Any

import duckdb
import pyarrow as pa
import pyarrow.compute as pc
from openlakehouse.config import get_settings
from openlakehouse.lakehouse.tables import conform, ensure_namespace, ensure_table, set_properties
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
from pyiceberg.expressions import AlwaysTrue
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

from . import source
from .rules import AUCTION_CONTRACT, DAY_CONTRACT, INTEREST_CONTRACT, MONTH_CONTRACT
from .transforms import (
    AUCTION_FACT_SQL,
    AUCTION_GAP_SQL,
    AUCTION_SQL,
    DAY_FACT_SQL,
    DAY_SQL,
    DIM_SQL,
    INTEREST_FACT_SQL,
    INTEREST_SQL,
    INTEREST_SUM_SQL,
    MONTH_FACT_SQL,
    MONTH_SQL,
    SUM_SQL,
)

BRONZE = "brz_debt.records_raw"
DAYS = "slv_debt.days"
SECURITIES = "slv_debt.securities"
RATES = "slv_debt.rates"
INTEREST = "slv_debt.interest"
AUCTIONS = "slv_debt.auctions"
REJECTS = "slv_debt.rejects"
DIM_SECURITY = "gld_debt.dim_security"
FACT_DAY = "gld_debt.fct_debt_day"
FACT_MONTH = "gld_debt.fct_security_month"
FACT_INTEREST = "gld_debt.fct_interest_month"
FACT_AUCTION = "gld_debt.fct_auction"
SOURCE = "https://fiscaldata.treasury.gov/datasets"
AUCTION_SOURCE = "https://www.treasurydirect.gov/auctions/"
CREDIT = "Source: US Department of the Treasury, Fiscal Data"
WATERMARK = "olh.watermark.bronze_ingested_at"

Column = tuple[str, Any, str]
_META: list[Column] = [
    ("_batch_id", StringType(), "Pipeline run that loaded it"),
    ("_ingested_at", TimestamptzType(), "When it was loaded (UTC)"),
]
_AMOUNTS: list[Column] = [
    ("total_usd", DoubleType(), "Debt in US dollars"),
    ("public_usd", DoubleType(), "Owed to others than the government itself, in US dollars"),
    ("government_usd", DoubleType(), "Owed to funds of the government, such as Social Security, in US dollars"),
]


def _schema(columns: list[Column], key: int = 0) -> Schema:
    """The first ``key`` columns are required and identify a row."""
    return Schema(
        *[NestedField(i, name, kind, required=i <= key, doc=doc) for i, (name, kind, doc) in enumerate(columns, 1)],
        identifier_field_ids=list(range(1, key + 1)),
    )


_SECURITY: list[Column] = [
    ("security_key", StringType(), "Kind of security, such as bills: joins to dim_security"),
    ("month_end", DateType(), "Last day of the month"),
]
_NAMES: list[Column] = [
    ("security", StringType(), "Name of the kind of security"),
    ("is_marketable", BooleanType(), "Whether investors can trade it"),
]
BRONZE_SCHEMA = _schema(
    [
        ("dataset", StringType(), "day, month, rate, interest or auction: which of the Treasury's tables"),
        ("record", StringType(), "The row as delivered, as JSON"),
        ("_source", StringType(), CREDIT),
        *_META,
    ]
)
DAYS_SCHEMA = _schema([("record_date", DateType(), "Working day"), *_AMOUNTS, *_META], key=1)
SECURITIES_SCHEMA = _schema([*_SECURITY, *_NAMES, *_AMOUNTS, *_META], key=2)
RATES_SCHEMA = _schema(
    [*_SECURITY, *_NAMES, ("avg_rate_pct", DoubleType(), "Average interest a year, in percent"), *_META], key=2
)
INTEREST_SCHEMA = _schema(
    [
        ("category", StringType(), "Interest on public issues, or to funds of the government"),
        ("expense_group", StringType(), "Kind of expense, such as accrued interest or the discount of bills"),
        ("expense_type", StringType(), "Which securities"),
        ("month_end", DateType(), "Last day of the month"),
        ("is_public", BooleanType(), "Paid to others than the government itself"),
        ("month_usd", DoubleType(), "Interest of the month, in US dollars. Negative: a premium that was received"),
        ("year_to_date_usd", DoubleType(), "Interest since October, when the financial year begins, in US dollars"),
        *_META,
    ],
    key=4,
)
_AUCTION_KEY: list[Column] = [
    ("cusip", StringType(), "Number of the security. The same one is sold again when an auction is a reopening"),
    ("auction_date", DateType(), "Day of the auction"),
]
_AUCTION: list[Column] = [
    ("security_key", StringType(), "Kind of security, such as bills: joins to dim_security"),
    ("term", StringType(), "How long it runs, such as 10-Year or 4-Week. A reopened note keeps its first length"),
    ("is_reopening", BooleanType(), "More of a security that was sold before"),
    ("issue_date", DateType(), "Day on which buyers pay"),
    ("maturity_date", DateType(), "Day on which the Treasury pays back"),
    ("offered_usd", DoubleType(), "Amount that the Treasury offered, in US dollars"),
    ("bids_usd", DoubleType(), "All bids, in US dollars"),
    ("sold_usd", DoubleType(), "Amount that was sold, in US dollars"),
]
AUCTIONS_SCHEMA = _schema(
    [
        *_AUCTION_KEY,
        *_AUCTION,
        ("competitive_usd", DoubleType(), "Of this to bidders who named a yield"),
        ("bid_to_cover", DoubleType(), "Bids for each dollar that was sold, without the Federal Reserve"),
        ("yield_pct", DoubleType(), "Highest accepted yield, in percent a year"),
        ("margin_pct", DoubleType(), "Floating rate notes: percent a year above the rate of 13-week bills"),
        ("indirect_usd", DoubleType(), "Sold to indirect bidders"),
        ("direct_usd", DoubleType(), "Sold to direct bidders"),
        ("dealers_usd", DoubleType(), "Sold to primary dealers"),
        ("federal_reserve_usd", DoubleType(), "Taken by the Federal Reserve for debt that ran out"),
        *_META,
    ],
    key=2,
)
REJECTS_SCHEMA = _schema(
    [
        ("dataset", StringType(), "day, month, rate, interest or auction"),
        ("record", StringType(), "The row as delivered, as JSON"),
        ("reason", StringType(), "Why it was set aside"),
        *_META,
    ]
)
DIM_SCHEMA = _schema(
    [
        ("security_key", StringType(), "The key that fct_security_month joins to, such as bills"),
        *_NAMES,
        ("kind", StringType(), "How long it runs, or that it is not traded"),
        ("first_month", DateType(), "First loaded month"),
        ("last_month", DateType(), "Last loaded month"),
        ("months", LongType(), "Number of loaded months"),
    ],
    key=1,
)
FACT_DAY_SCHEMA = _schema(
    [
        ("record_date", DateType(), "Working day"),
        ("total_usd", DoubleType(), "What the US government owes, in US dollars"),
        ("public_usd", DoubleType(), "Of this to others than the government itself. None before September 1997"),
        ("government_usd", DoubleType(), "Of this to funds of the government, such as Social Security"),
        ("change_1d_usd", DoubleType(), "Change since the working day before, in US dollars"),
        ("change_1y_usd", DoubleType(), "Change since a year before, in US dollars"),
        ("change_1y_pct", DoubleType(), "Change since a year before, in percent"),
    ],
    key=1,
)
FACT_MONTH_SCHEMA = _schema(
    [
        *_SECURITY,
        *_AMOUNTS,
        ("share_pct", DoubleType(), "Share of the whole debt, in percent"),
        ("avg_rate_pct", DoubleType(), "Average interest a year on this kind, in percent"),
        (
            "interest_a_year_usd",
            DoubleType(),
            "total_usd * avg_rate_pct: a year of interest at this rate, in US dollars",
        ),
        ("change_1y_pct", DoubleType(), "Change of total_usd since a year before, in percent"),
    ],
    key=2,
)
FACT_INTEREST_SCHEMA = _schema(
    [
        ("month_end", DateType(), "Last day of the month"),
        ("fiscal_year", IntegerType(), "Financial year of the government: 2026 is October 2025 to September 2026"),
        ("interest_usd", DoubleType(), "What the interest of the month cost, in US dollars"),
        ("public_usd", DoubleType(), "Of this to others than the government itself"),
        ("government_usd", DoubleType(), "Of this to funds of the government, such as Social Security"),
        ("fiscal_year_to_date_usd", DoubleType(), "Interest since October, in US dollars"),
        ("interest_12m_usd", DoubleType(), "Interest of the last twelve months. Empty until there are twelve"),
        ("change_1y_pct", DoubleType(), "Change of interest_12m_usd since a year before, in percent"),
    ],
    key=1,
)

FACT_AUCTION_SCHEMA = _schema(
    [
        *_AUCTION_KEY,
        *_AUCTION,
        ("is_test", BooleanType(), "A test of the emergency system with 25 million dollars. Leave it out"),
        ("bid_to_cover", DoubleType(), "Bids for each dollar that was sold: higher is more demand. Since 1994"),
        ("bid_to_cover_before", DoubleType(), "Average bid_to_cover of the six auctions before of this kind and term"),
        ("yield_pct", DoubleType(), "Highest accepted yield, % a year. Bonds against inflation: above inflation"),
        ("yield_change_pct", DoubleType(), "Change since the auction before of this kind and term, percentage points"),
        ("margin_pct", DoubleType(), "Floating rate notes: percent a year above the rate of 13-week bills"),
        (
            "indirect_share_pct",
            DoubleType(),
            "Share of indirect bidders, %: funds and foreign central banks. Since 2008",
        ),
        ("direct_share_pct", DoubleType(), "Share of direct bidders, %: others who bid themselves. Since 2008"),
        ("dealers_share_pct", DoubleType(), "Share of primary dealers, %: banks that have to bid. Since 2008"),
        ("federal_reserve_usd", DoubleType(), "Taken by the Federal Reserve for debt that ran out, in US dollars"),
    ],
    key=2,
)


def _t(ident: str) -> str:
    return f"lakehouse.{ident}"


def this_year() -> int:
    return dt.datetime.now(dt.UTC).year


def check(p: dict[str, Any]) -> None:
    if p.get("from_year") is not None and not source.FIRST_YEAR <= int(p["from_year"]) <= this_year():
        raise ValueError(f"from_year must be from {source.FIRST_YEAR} to {this_year()}")


def first_years(ctx: StepContext) -> dict[str, int]:
    """For each table the year that was asked for. Without one, everything at first, and later the year before the
    newest day. An installation from before a table was added has none of it, and gets all of it then."""
    if ctx.params.get("from_year"):
        return dict.fromkeys(source.DATASETS, int(ctx.params["from_year"]))

    def since(table: str, column: str) -> int:
        if ctx.catalog.table_exists(table):
            newest = ctx.sql(f"SELECT max({column}) AS d FROM {_t(table)}")["d"][0].as_py()
            if newest:
                return max(newest.year - 1, source.FIRST_YEAR)
        return source.FIRST_YEAR

    return {
        **dict.fromkeys(source.DATASETS, since(DAYS, "record_date")),
        "interest": since(INTEREST, "month_end"),
        "auction": since(AUCTIONS, "auction_date"),
    }


# ---------------------------------------------------------------------------------------------- steps
def ingest(ctx: StepContext) -> StepOutcome:
    years = first_years(ctx)
    first = min(years.values())
    ensure_namespace(ctx.catalog, "brz_debt", {"comment": f"Bronze: records as delivered. {CREDIT}"})
    tbl = ensure_table(ctx.catalog, BRONZE, BRONZE_SCHEMA, properties={"comment": f"As delivered. {CREDIT}"})
    ctx.log(f"Asking the US Treasury for everything since {first}")
    found = dict(source.fetch(get_settings().debt_url, years))
    found["auction"] = [*found["auction"], *source.fetch_recent(get_settings().treasury_direct_url)]
    # In the first days of a year, nothing of it may be there yet.
    empty = [name for name, rows in found.items() if not rows]
    if not ctx.quality(BRONZE, "each table has rows", not empty, ", ".join(empty) or "all", "all"):
        raise DataQualityError(f"The US Treasury has no rows since {first} in: {', '.join(empty)}")
    rows = [(name, json.dumps(r)) for name, records in found.items() for r in records]
    now = dt.datetime.now(dt.UTC)
    data = pa.table(
        {
            "dataset": [name for name, _ in rows],
            "record": [record for _, record in rows],
            "_source": [SOURCE] * len(rows),
            "_batch_id": [ctx.run_id] * len(rows),
            "_ingested_at": pa.array([now] * len(rows), pa.timestamp("us", tz="UTC")),
        }
    )
    tbl.append(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SOURCE, AUCTION_SOURCE], [BRONZE])
    counts = ", ".join(f"{len(r)} rows by {name}" for name, r in found.items())
    return StepOutcome(rows_in=len(rows), rows_out=len(rows), message=f"since {first}: {counts}")


def refine(ctx: StepContext) -> StepOutcome:
    """Check the new rows of Bronze and put them into Silver, in place of rows with the same key."""
    ensure_namespace(ctx.catalog, "slv_debt", {"comment": f"Silver: checked records. {CREDIT}"})
    tables = {
        ident: ensure_table(ctx.catalog, ident, schema, properties={"comment": f"{what}. {CREDIT}"})
        for ident, schema, what in (
            (DAYS, DAYS_SCHEMA, "The debt of each working day"),
            (SECURITIES, SECURITIES_SCHEMA, "The debt at the end of each month by kind of security"),
            (RATES, RATES_SCHEMA, "The average interest on each kind of security"),
            (INTEREST, INTEREST_SCHEMA, "What the interest of each month cost, by kind of expense"),
            (AUCTIONS, AUCTIONS_SCHEMA, "Every auction of new debt with a result"),
            (REJECTS, REJECTS_SCHEMA, "Rows that were set aside"),
        )
    }
    wm = tables[DAYS].properties.get(WATERMARK)
    batch = ctx.sql(f"SELECT * FROM {_t(BRONZE)}" + (f" WHERE _ingested_at > TIMESTAMPTZ '{wm}'" if wm else ""))
    ctx.log(f"{batch.num_rows} new rows in Bronze (watermark={wm})")
    if batch.num_rows == 0:
        return StepOutcome(rows_in=0, rows_out=0, message="no new bronze rows")
    con = duckdb.connect()
    con.register("raw", batch)
    con.execute("CREATE TABLE batch AS SELECT * REPLACE (record::JSON AS record) FROM raw")
    con.execute(f"CREATE TABLE days AS {DAY_SQL}")
    con.execute(f"CREATE TABLE months AS {MONTH_SQL}")
    con.execute(f"CREATE TABLE interest AS {INTEREST_SQL}")
    con.execute(f"CREATE TABLE auctions AS {AUCTION_SQL}")
    bad = con.sql(
        "SELECT 'day' AS dataset, raw AS record, reason, _batch_id, _ingested_at FROM days WHERE reason IS NOT NULL "
        "UNION ALL SELECT dataset, raw, reason, _batch_id, _ingested_at FROM months WHERE reason IS NOT NULL "
        "UNION ALL SELECT 'interest', raw, reason, _batch_id, _ingested_at FROM interest WHERE reason IS NOT NULL "
        "UNION ALL SELECT 'auction', raw, reason, _batch_id, _ingested_at FROM auctions WHERE reason IS NOT NULL"
    ).to_arrow_table()
    good = {
        DAYS: con.sql("SELECT * FROM days WHERE reason IS NULL").to_arrow_table(),
        SECURITIES: con.sql("SELECT * FROM months WHERE reason IS NULL AND dataset = 'month'").to_arrow_table(),
        RATES: con.sql("SELECT * FROM months WHERE reason IS NULL AND dataset = 'rate'").to_arrow_table(),
        INTEREST: con.sql("SELECT * FROM interest WHERE reason IS NULL").to_arrow_table(),
        AUCTIONS: con.sql("SELECT * FROM auctions WHERE reason IS NULL").to_arrow_table(),
    }
    n = sum(t.num_rows for t in good.values())
    rate = bad.num_rows / max(n + bad.num_rows, 1)
    ok = all(t.num_rows for t in good.values()) and rate < 0.05
    if not ctx.quality(DAYS, "less than 5% of the rows set aside", ok, f"{rate:.3%}", "< 5%"):
        raise DataQualityError(f"{bad.num_rows} of {n + bad.num_rows} rows broke a rule: the source may have changed")
    if bad.num_rows:
        tables[REJECTS].append(conform(bad, tables[REJECTS]), snapshot_properties={"olh.run_id": ctx.run_id})
        ctx.log(f"Set {bad.num_rows} rows aside in {REJECTS}", "WARN")
    for ident, data in good.items():
        keys = {
            DAYS: ["record_date"],
            INTEREST: ["category", "expense_group", "expense_type", "month_end"],
            AUCTIONS: ["auction_date", "cusip"],
        }.get(ident, ["security_key", "month_end"])
        tbl = tables[ident]
        con.register("new", data)
        con.register("before", ctx.sql(f"SELECT * FROM {_t(ident)}"))
        kept = con.sql(f"SELECT * FROM before ANTI JOIN new USING ({', '.join(keys)})").to_arrow_table()
        tbl.overwrite(
            pa.concat_tables([conform(data, tbl), conform(kept, tbl)]).sort_by([(k, "ascending") for k in keys]),
            overwrite_filter=AlwaysTrue(),
            snapshot_properties={"olh.run_id": ctx.run_id},
        )
    # Last: a run that fails before this reads the same Bronze rows again.
    set_properties(ctx.catalog.load_table(DAYS), **{WATERMARK: pc.max(batch["_ingested_at"]).as_py().isoformat()})
    ctx.lineage([BRONZE], [DAYS, SECURITIES, RATES, INTEREST, AUCTIONS, REJECTS])
    newest = pc.max(good[DAYS]["record_date"]).as_py()
    return StepOutcome(
        rows_in=batch.num_rows, rows_out=n, message=f"{n} rows, {bad.num_rows} set aside, newest day {newest}"
    )


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_debt", {"comment": f"Gold: what the US government owes. {CREDIT}"})
    dim, day, month, interest, auction = (
        ensure_table(ctx.catalog, ident, schema, properties={"comment": f"{what}. {CREDIT}"})
        for ident, schema, what in (
            (DIM_SECURITY, DIM_SCHEMA, "Kinds of securities with which the US government borrows"),
            (FACT_DAY, FACT_DAY_SCHEMA, "The US national debt by day, with changes, calculated"),
            (
                FACT_MONTH,
                FACT_MONTH_SCHEMA,
                "The US national debt by month and kind of security, with interest, calculated. "
                "Join dim_security on security_key",
            ),
            (
                FACT_INTEREST,
                FACT_INTEREST_SCHEMA,
                "What the interest on the US national debt cost by month",
            ),
            (
                FACT_AUCTION,
                FACT_AUCTION_SCHEMA,
                "Every auction in which the US government borrowed since 1993: yield, demand and kinds of buyers. "
                "Compare only auctions of the same kind and term. Join dim_security on security_key",
            ),
        )
    )
    con = duckdb.connect()
    for name, ident in (
        ("days", DAYS),
        ("amounts", SECURITIES),
        ("rates", RATES),
        ("interest", INTEREST),
        ("auctions", AUCTIONS),
    ):
        con.register(name, ctx.sql(f"SELECT * FROM {_t(ident)}"))
    n = con.execute("SELECT count(*) FROM amounts").fetchall()[0][0]
    securities = con.sql(f"{DIM_SQL} ORDER BY security_key").to_arrow_table()
    by_day = con.sql(f"{DAY_FACT_SQL} ORDER BY record_date").to_arrow_table()
    by_month = con.sql(f"{MONTH_FACT_SQL} ORDER BY month_end, security_key").to_arrow_table()
    con.execute(f"CREATE TABLE interest_months AS {INTEREST_FACT_SQL}")
    by_interest = con.sql("SELECT * FROM interest_months ORDER BY month_end").to_arrow_table()
    by_auction = con.sql(f"{AUCTION_FACT_SQL} ORDER BY auction_date, cusip").to_arrow_table()
    gaps = con.execute(AUCTION_GAP_SQL).fetchall()
    off, off_interest = con.execute(SUM_SQL).fetchall(), con.execute(INTEREST_SUM_SQL).fetchall()
    checks = [
        ctx.quality(FACT_MONTH, "one row for each checked amount", by_month.num_rows == n > 0, by_month.num_rows, n),
        ctx.quality(
            FACT_MONTH,
            "the securities add up to the debt of the day",
            not off,
            ", ".join(f"{m}: {a:.0f} and {b:.0f}" for m, a, b in off[:3]) or "all",
            "to 0.1%",
        ),
    ]
    if not all(checks):
        raise DataQualityError("the debt by security and the debt by day do not fit together")
    if not ctx.quality(
        FACT_INTEREST,
        "the months add up to the interest since October",
        not off_interest,
        ", ".join(f"{m}: {a:.0f} and {b:.0f}" for m, a, b in off_interest[:3]) or "all",
        "to 1000 dollars",
    ):
        raise DataQualityError("the interest of the months and of the financial year do not fit together")
    # A warning only: the rest is right, and a load of the whole history can fill the gap.
    ctx.quality(
        FACT_AUCTION,
        "no three weeks without an auction",
        not gaps,
        ", ".join(f"{a} to {b}" for a, b in gaps[:3]) or "none",
        "none",
        warn_only=True,
    )
    validate(ctx, FACT_DAY, DAY_CONTRACT, by_day)
    validate(ctx, FACT_MONTH, MONTH_CONTRACT, by_month)
    validate(ctx, FACT_INTEREST, INTEREST_CONTRACT, by_interest)
    validate(ctx, FACT_AUCTION, AUCTION_CONTRACT, by_auction)
    # Only after every check: a run that fails leaves Gold as it was. The dimension goes first, so that no fact is
    # without its security in between.
    for tbl, data in (
        (dim, securities),
        (month, by_month),
        (day, by_day),
        (interest, by_interest),
        (auction, by_auction),
    ):
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage(
        [DAYS, SECURITIES, RATES, INTEREST, AUCTIONS],
        [DIM_SECURITY, FACT_DAY, FACT_MONTH, FACT_INTEREST, FACT_AUCTION],
    )
    return StepOutcome(
        rows_in=n,
        rows_out=by_day.num_rows + by_month.num_rows,
        snapshot_id=ctx.catalog.load_table(FACT_DAY).current_snapshot().snapshot_id,
        message=f"{by_day.num_rows} days, {securities.num_rows} kinds of securities, {by_auction.num_rows} auctions",
    )


pipeline = Pipeline(
    name="debt_medallion",
    title="US national debt: Bronze → Silver → Gold",
    description="Loads what the US government owes from the US Treasury, for each working day since 1993 and by "
    "kind of security since 2001, and every auction of new debt, and builds a dimension of securities, the debt "
    "with its changes, what its interest costs, and the yield, demand and buyers of each auction in Gold.",
    domain="debt",
    example="How much did the US national debt grow in the last year?",
    refresh=Refresh("0 22 * * 1-5", params={"from_year": None}),
    headlines=(
        Headline("Debt of the US government", "gld_debt.fct_debt_day", "total_usd", "record_date", "USD"),
        Headline(
            "Interest that the US government paid in twelve months",
            "gld_debt.fct_interest_month",
            "interest_12m_usd",
            "month_end",
            "USD",
        ),
    ),
    joins=(Join(FACT_MONTH, DIM_SECURITY, "security_key"), Join(FACT_AUCTION, DIM_SECURITY, "security_key")),
    topics=(
        "national debt",
        "government debt",
        "public debt",
        "federal debt",
        "us debt",
        "debt of the us",
        "interest on the debt",
        "interest expense",
        "treasury auction",
        "bond auction",
        "bid to cover",
    ),
    params=[
        Param(
            "from_year",
            "integer",
            None,
            "First year to load, from 1993. Empty: everything on the first run, later the last two years",
        ),
    ],
    steps=[
        Step("ingest", "Download the five tables and append them", ingest, [SOURCE, AUCTION_SOURCE], [BRONZE]),
        Step(
            "refine",
            "Check each row, set bad ones aside",
            refine,
            [BRONZE],
            [DAYS, SECURITIES, RATES, INTEREST, AUCTIONS, REJECTS],
        ),
        Step(
            "build_gold",
            "Build the securities, the debt by day and by month, the interest and the auctions",
            build_gold,
            [DAYS, SECURITIES, RATES, INTEREST, AUCTIONS],
            [DIM_SECURITY, FACT_DAY, FACT_MONTH, FACT_INTEREST, FACT_AUCTION],
        ),
    ],
    validate=check,
)
