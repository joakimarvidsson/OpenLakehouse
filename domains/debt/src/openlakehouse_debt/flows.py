"""What the US government takes in and pays out each day: the Daily Treasury Statement → Bronze → Silver → Gold
(ADR-0251). It asks the same service as the debt and the budget pipelines.

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_government_cash.statement_raw``  lines of the statement as delivered
* ``slv_government_cash.item_day``       each line and day, in US dollars
* ``gld_government_cash.dim_item``       the lines, such as NASA, with their themes
* ``gld_government_cash.fct_item_day``   each line by day
* ``gld_government_cash.fct_day``        income, spending and the balance by day, with twelve months
* ``gld_government_cash.fct_theme_month``  themes such as Social Security by month
* ``gld_government_cash.fct_theme_year``   and by financial year, against the same days of the year before
"""

from __future__ import annotations

import datetime as dt
from typing import Any

import duckdb
import httpx
import pyarrow as pa
import pyarrow.compute as pc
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
from pyiceberg.expressions import GreaterThanOrEqual
from pyiceberg.schema import Schema
from pyiceberg.types import BooleanType, DateType, DoubleType, IntegerType, StringType

from . import flows_sql as sql
from . import rules, source
from .flows_names import FINANCING, theme
from .pipeline import _META, CREDIT, SOURCE, Column, _schema, _t

RAW, SILVER = "brz_government_cash.statement_raw", "slv_government_cash.item_day"
ITEM, ITEM_DAY = "gld_government_cash.dim_item", "gld_government_cash.fct_item_day"
DAY = "gld_government_cash.fct_day"
MONTH, YEAR = "gld_government_cash.fct_theme_month", "gld_government_cash.fct_theme_year"
FIRST_YEAR = 2005
NOTE = (
    f"{CREDIT}, Daily Treasury Statement, public domain. Money that really moved on the day, so months differ a little "
    "from the budget in gld_budget"
)

_TEXT, _NUM, _INT, _YES, _DATE = StringType(), DoubleType(), IntegerType(), BooleanType(), DateType()
_DAY: Column = ("day", _DATE, "Working day")
_DIRECTION: Column = ("direction", _TEXT, "Deposits: money that came in. Withdrawals: money that went out")
_ITEM: Column = ("item", _TEXT, "Line of the statement as the Treasury writes it. It renames lines every few years")
_THEME: Column = (
    "theme",
    _TEXT,
    "What it is about, the same over all years: Income and payroll taxes, Customs duties, Social Security, Medicare, "
    "Medicaid, Defense, Interest on the debt, Veterans, Tax refunds and others. Customs refunds and border agency: "
    "since May 2026 mostly tariffs paid back to importers",
)
_FINANCING: Column = (
    "is_financing",
    _YES,
    "New debt, debt paid back and moves between accounts. This is no income and no spending: leave it out of sums",
)
_FISCAL: Column = ("fiscal_year", _INT, "Financial year: 2026 is October 2025 to September 2026")
_CHANGE: Column = ("change_1y_pct", _NUM, "Change against year_before_usd, %")
RAW_SCHEMA = _schema(
    [
        ("record_date", _DATE, "Working day"),
        *(
            (name, _TEXT, doc)
            for name, doc in (
                ("account_type", "Account, or total of the day"),
                ("transaction_type", "Deposits or Withdrawals"),
                ("transaction_catg", "Line of the statement"),
                ("transaction_catg_desc", "The line within Other Deposits and Other Withdrawals"),
                ("transaction_today_amt", "Millions of US dollars on this day"),
                ("src_line_nbr", "Number of the line"),
            )
        ),
        *_META,
    ]
)
SILVER_SCHEMA = _schema([_DAY, _DIRECTION, _ITEM, ("usd", _NUM, "US dollars on this day"), *_META], key=3)
# Table: columns, how many are the key, comment, contract
GOLD: dict[str, tuple[Schema, str, Any]] = {
    ident: (_schema(columns, key), f"{comment}. {NOTE}", contract)
    for ident, columns, key, comment, contract in (
        (
            ITEM,
            [
                ("item_id", _INT, "Line of the statement"),
                _ITEM,
                _DIRECTION,
                _THEME,
                _FINANCING,
                ("first_day", _DATE, "First day with money"),
                ("last_day", _DATE, "Last day with money. An old one: the line has another name now"),
                ("total_usd", _NUM, "All of it since October 2005, US dollars"),
            ],
            1,
            "Lines of the daily statement of the US government, such as NASA or SNAP, and their themes",
            rules.FLOW_ITEM,
        ),
        (
            DAY,
            [
                _DAY,
                _FISCAL,
                ("income_usd", _NUM, "Taxes and other income of the day, without new debt, US dollars"),
                ("spending_usd", _NUM, "Spending and tax refunds of the day, without debt paid back, US dollars"),
                ("balance_usd", _NUM, "Income without spending. Below zero: a deficit"),
                (
                    "customs_usd",
                    _NUM,
                    "Customs duties (tariffs) taken in on the day, US dollars. Paid back: customs_paid_out_usd",
                ),
                ("interest_usd", _NUM, "Interest paid on the debt on this day, US dollars"),
                ("income_12m_usd", _NUM, "Income of the twelve months until this day. Never add days of this"),
                ("spending_12m_usd", _NUM, "Spending of the twelve months until this day"),
                ("balance_12m_usd", _NUM, "Balance of the twelve months until this day"),
                ("customs_12m_usd", _NUM, "Customs duties of the twelve months until this day"),
                ("interest_12m_usd", _NUM, "Interest of the twelve months until this day"),
                (
                    "customs_paid_out_usd",
                    _NUM,
                    "Paid out by the customs agency on the day: tariffs paid back to importers, with its own costs of "
                    "1 to 2 billion dollars a month. For all tariffs paid back, add the days since 2026-05-01, when it "
                    "began",
                ),
                (
                    "customs_paid_out_12m_usd",
                    _NUM,
                    "Paid out by the customs agency in twelve months",
                ),
            ],
            1,
            "What the US government took in and paid out on each working day since October 2005, with tariffs taken in "
            "and paid back, interest and twelve months. The newest day is one or two working days old",
            rules.FLOW_DAY,
        ),
        (
            ITEM_DAY,
            [
                _DAY,
                ("item_id", _INT, "Line of the statement. Joins to dim_item"),
                _DIRECTION,
                _THEME,
                _ITEM,
                _FINANCING,
                ("usd", _NUM, "US dollars on this day"),
            ],
            2,
            "Each line of the daily statement of the US government by day: what NASA, SNAP or FEMA moved",
            rules.FLOW_ITEM_DAY,
        ),
        (
            MONTH,
            [
                ("month", _DATE, "First day of the month"),
                _DIRECTION,
                _THEME,
                _FINANCING,
                ("usd", _NUM, "US dollars in the month"),
                ("year_before_usd", _NUM, "The same month a year before. For a month that is not over: its same days"),
                _CHANGE,
                ("last_12m_usd", _NUM, "Twelve months until this one. Never add months of this"),
                ("is_complete", _YES, "The month is over"),
            ],
            3,
            "Taxes, customs, Social Security, Medicare, defense, interest and other themes of the US government by "
            "month since October 2005",
            rules.FLOW_MONTH,
        ),
        (
            YEAR,
            [
                _FISCAL,
                _DIRECTION,
                _THEME,
                _FINANCING,
                ("usd", _NUM, "US dollars in the financial year, until now if it is not over"),
                ("share_pct", _NUM, "Part of all income, or of all spending, of the year, %"),
                ("year_before_usd", _NUM, "The year before. For a year that is not over: its same days"),
                _CHANGE,
                ("is_complete", _YES, "The financial year is over"),
            ],
            3,
            "What the US government takes in and spends money on, by theme and financial year, with shares. For what "
            "most money goes to, start here with direction = 'Withdrawals' AND NOT is_financing",
            rules.FLOW_YEAR,
        ),
    )
}


# ---------------------------------------------------------------------------------------------- steps
def _stamped(rows: pa.Table, run: str) -> pa.Table:
    now = pa.scalar(dt.datetime.now(dt.UTC), pa.timestamp("us", tz="UTC"))
    for name, value in (("_batch_id", run), ("_ingested_at", now)):
        rows = rows.append_column(name, pa.repeat(value, rows.num_rows))
    return rows


def ingest(ctx: StepContext, transport: httpx.BaseTransport | None = None, wait_s: float = 1.0) -> StepOutcome:
    """Everything at first, and later the year of the newest day. The Treasury corrects a few days afterwards."""
    ensure_namespace(ctx.catalog, "brz_government_cash", {"comment": f"Bronze: lines as delivered. {NOTE}"})
    comment = f"Lines of the daily statement, as delivered. {NOTE}"
    tbl = ensure_table(ctx.catalog, RAW, RAW_SCHEMA, properties={"comment": comment})
    ((newest, before),) = [
        tuple(r.values())
        for r in ctx.sql(
            f"SELECT max(record_date) AS newest, count(*) FILTER (year(record_date) = (SELECT max(year(record_date)) "  # noqa: S608
            f"FROM {_t(RAW)})) AS n FROM {_t(RAW)}"
        ).to_pylist()
    ]
    first = newest.year if newest else FIRST_YEAR
    ctx.log(f"Asking the US Treasury for the daily statements since {first}")
    ((_, rows),) = source.fetch(get_settings().debt_url, {"flows": first}, transport, wait_s, source.FLOWS)
    ctx.lineage([SOURCE], [RAW])
    if len(rows) < before:
        raise DataQualityError(f"The US Treasury has {len(rows)} lines since {first}, and there were {before} before")
    if not rows:
        raise DataQualityError(f"The US Treasury has no lines since {first}")
    data = pa.table({c: [r[c] for r in rows] for c in source.FLOWS["flows"][1]})
    days = data["record_date"].cast(pa.date32())
    data = data.set_column(0, "record_date", days)
    tbl.overwrite(
        conform(_stamped(data, ctx.run_id), tbl),
        overwrite_filter=GreaterThanOrEqual("record_date", f"{first}-01-01"),
        snapshot_properties={"olh.run_id": ctx.run_id},
    )
    return StepOutcome(
        rows_in=len(rows), rows_out=len(rows), message=f"{len(rows):,} lines since {first}, newest day {pc.max(days)}"
    )


def refine(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "slv_government_cash", {"comment": f"Silver: lines by day. {NOTE}"})
    comment = f"Each line of the daily statement and day. {NOTE}"
    tbl = ensure_table(ctx.catalog, SILVER, SILVER_SCHEMA, properties={"comment": comment})
    con = duckdb.connect()
    con.register("raw", ctx.sql(f"SELECT * FROM {_t(RAW)}"))  # noqa: S608
    con.execute(f"CREATE TABLE lines AS {sql.LINE_SQL}")
    ((broken, off, gaps),) = con.sql(sql.CHECK_SQL).fetchall()
    checks = [
        ctx.quality(SILVER, "each line has a day, a direction and an amount", broken == 0, broken, 0),
        ctx.quality(SILVER, "the lines add up to the Treasury's total of the day", off == 0, off, 0),
    ]
    ctx.quality(SILVER, "no week is missing", gaps == 0, gaps, 0, warn_only=True)
    if not all(checks):
        raise DataQualityError(
            f"{broken} lines have no day, direction or amount, and on {off} days the lines are not the total"
        )
    rows = con.sql(f"{sql.ITEM_DAY_SQL} ORDER BY day, direction, item").to_arrow_table()
    tbl.overwrite(conform(_stamped(rows, ctx.run_id), tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([RAW], [SILVER])
    return StepOutcome(rows_in=rows.num_rows, rows_out=rows.num_rows, message=f"{rows.num_rows:,} lines and days")


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_government_cash", {"comment": f"Gold: daily money of the US government. {NOTE}"})
    con = duckdb.connect()
    con.register("item_day", ctx.sql(f"SELECT day, direction, item, usd FROM {_t(SILVER)}"))  # noqa: S608
    lines = con.sql("SELECT DISTINCT direction, item FROM item_day").fetchall()
    themes = [theme(direction, item) for direction, item in lines]
    names = {
        "direction": [direction for direction, _ in lines],
        "item": [item for _, item in lines],
        "theme": themes,
        "is_financing": [t == FINANCING for t in themes],
    }
    con.register("names", pa.table(names))
    con.execute("CREATE TABLE flow AS SELECT * FROM item_day JOIN names USING (direction, item)")
    con.execute(f"CREATE TABLE dim_item AS {sql.DIM_SQL}")
    queries = {
        ITEM: "SELECT * FROM dim_item",
        DAY: sql.DAY_FACT_SQL,
        ITEM_DAY: sql.ITEM_FACT_SQL,
        MONTH: sql.MONTH_FACT_SQL,
        YEAR: sql.YEAR_FACT_SQL,
    }
    ready = {ident: con.sql(query).to_arrow_table() for ident, query in queries.items()}
    # Everything is checked before the first table changes.
    for ident, data in ready.items():
        validate(ctx, ident, GOLD[ident][2], data)
    for ident, data in ready.items():
        schema, comment, _ = GOLD[ident]
        tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": comment})
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SILVER], list(GOLD))
    newest = ready[DAY].slice(ready[DAY].num_rows - 1).to_pylist()[0]
    n = sum(data.num_rows for data in ready.values())
    return StepOutcome(
        rows_in=n,
        rows_out=n,
        snapshot_id=ctx.catalog.load_table(DAY).current_snapshot().snapshot_id,
        message=f"{newest['day']}: {newest['income_usd'] / 1e9:.1f} billion dollars in, "
        f"{newest['spending_usd'] / 1e9:.1f} out",
    )


pipeline = Pipeline(
    name="government_cash_medallion",
    title="Daily money of the US government: Bronze → Silver → Gold",
    description="Loads the Daily Treasury Statement: what the US government took in and paid out on each working day "
    "since October 2005, in 700 lines from customs to NASA. Builds themes that stay the same when the Treasury "
    "renames its lines, the days with twelve months, and months and financial years against the same days of the year "
    "before in Gold.",
    domain="debt",
    example="How much does the US government spend on Social Security each month?",
    refresh=Refresh("25 22 * * 1-5"),
    headlines=(
        Headline("US customs duties until today, twelve months", DAY, "customs_12m_usd", "day", "USD"),
        Headline(
            "Paid back by US customs, with its costs, twelve months", DAY, "customs_paid_out_12m_usd", "day", "USD"
        ),
        Headline("Interest paid by the US government, twelve months", DAY, "interest_12m_usd", "day", "USD"),
    ),
    joins=(Join(ITEM_DAY, ITEM, "item_id"),),
    topics=(
        "daily treasury statement",
        "government spend on",
        "government spends on",
        "government spend money",
        "spending on social security",
        "social security payments",
        "social security each month",
        "tariffs collected",
        "tariffs a day",
        "tariffs paid back",
        "tariff refunds",
        "customs each day",
        "government payments",
        "tax refunds",
        "snap",
        "food stamps",
        "spending of nasa",
        "money for fema",
        "federal salaries",
        "medicaid grants",
    ),
    steps=[
        Step("ingest", "Download the statements since the newest year", ingest, [SOURCE], [RAW]),
        Step("refine", "Check that the lines add up to each day", refine, [RAW], [SILVER]),
        Step("build_gold", "Themes, days, months and years", build_gold, [SILVER], list(GOLD)),
    ],
)
