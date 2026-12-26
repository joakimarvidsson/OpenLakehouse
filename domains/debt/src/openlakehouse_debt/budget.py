"""Budget medallion pipeline: what the US government earns, spends and has in its account, from the US Treasury → Bronze
→ Silver → Gold (ADR-0150). It asks the same service as the debt pipeline.

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_budget.records_raw``          rows of the Treasury's two tables as delivered (append-only)
* ``slv_budget.lines``                each line of the budget in each month, and the totals
* ``slv_budget.cash``                 the money in the main account at the end of each working day
* ``slv_budget.rejects``              rows that were set aside, with the reason
* ``gld_budget.dim_budget_line``      every tax and every field of spending, in plain words
* ``gld_budget.fct_budget_month``     each line by month, with twelve months; joins on ``line_key``
* ``gld_budget.fct_budget_total_month``  receipts, spending and the deficit by month
* ``gld_budget.fct_cash_day``         the money in the main account by day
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
from pyiceberg.types import BooleanType, DateType, DoubleType, IntegerType, StringType

from . import source
from .budget_sql import (
    CASH_FACT_SQL,
    CASH_SQL,
    DIM_SQL,
    GAP_SQL,
    LINE_SQL,
    LINES,
    MONTH_FACT_SQL,
    SUM_SQL,
    TOTAL_FACT_SQL,
)
from .pipeline import _META, CREDIT, SOURCE, WATERMARK, Column, _schema, _t, this_year
from .rules import BUDGET_MONTH_CONTRACT, BUDGET_TOTAL_CONTRACT, CASH_CONTRACT

BRONZE = "brz_budget.records_raw"
LINE = "slv_budget.lines"
CASH = "slv_budget.cash"
REJECTS = "slv_budget.rejects"
DIM_LINE = "gld_budget.dim_budget_line"
FACT_MONTH = "gld_budget.fct_budget_month"
FACT_TOTAL = "gld_budget.fct_budget_total_month"
FACT_CASH = "gld_budget.fct_cash_day"
FIRST_YEAR = 2005

_MONTH: Column = ("month_end", DateType(), "Last day of the month")
_FISCAL: Column = ("fiscal_year", IntegerType(), "Financial year: 2026 is October 2025 to September 2026")
BRONZE_SCHEMA = _schema(
    [
        ("dataset", StringType(), "budget or cash: which of the Treasury's tables"),
        ("record", StringType(), "The row as delivered, as JSON"),
        ("_source", StringType(), CREDIT),
        *_META,
    ]
)
LINE_SCHEMA = _schema(
    [
        ("line_key", StringType(), "Line of the budget, such as customs_duties, or total"),
        ("side", StringType(), "Receipts or Spending"),
        _MONTH,
        ("line", StringType(), "Name as the Treasury writes it"),
        ("is_total", BooleanType(), "The total that the Treasury prints below the lines"),
        ("month_usd", DoubleType(), "Amount of the month, in US dollars"),
        ("year_to_date_usd", DoubleType(), "Since October, with corrections of the months before, in US dollars"),
        *_META,
    ],
    key=3,
)
CASH_SCHEMA = _schema(
    [
        ("record_date", DateType(), "Working day"),
        ("cash_usd", DoubleType(), "Money in the main account at the end of the day, in US dollars"),
        *_META,
    ],
    key=1,
)
REJECTS_SCHEMA = _schema(
    [
        ("dataset", StringType(), "budget or cash"),
        ("record", StringType(), "The row as delivered, as JSON"),
        ("reason", StringType(), "Why it was set aside"),
        *_META,
    ]
)
DIM_SCHEMA = _schema(
    [
        ("line_key", StringType(), "The key that fct_budget_month joins to, such as customs_duties"),
        ("line", StringType(), "Name as the Treasury writes it"),
        ("side", StringType(), "Receipts (taxes and other income) or Spending"),
        (
            "line_group",
            StringType(),
            "Income taxes, Payroll taxes, Customs duties or Other income; Pensions and support, Health, "
            "Defense and veterans, Interest or Other spending",
        ),
        ("meaning", StringType(), "What it is, in plain words"),
        ("first_month", DateType(), "First loaded month"),
        ("last_month", DateType(), "Last loaded month"),
    ],
    key=1,
)
FACT_MONTH_SCHEMA = _schema(
    [
        ("line_key", StringType(), "Which tax or field of spending: joins to dim_budget_line"),
        _MONTH,
        _FISCAL,
        ("amount_usd", DoubleType(), "Earned or spent in the month, in US dollars. Below zero: more was paid back"),
        ("fiscal_year_to_date_usd", DoubleType(), "Since October. In September: the whole financial year"),
        ("last_12m_usd", DoubleType(), "The last twelve months, with later corrections. Never add months of this"),
        ("change_1y_usd", DoubleType(), "Change of last_12m_usd since a year before, in US dollars"),
        ("change_1y_pct", DoubleType(), "Change of last_12m_usd since a year before, in percent"),
        ("share_12m_pct", DoubleType(), "Share of all receipts, or of all spending, in the last twelve months, %"),
    ],
    key=2,
)
FACT_TOTAL_SCHEMA = _schema(
    [
        _MONTH,
        _FISCAL,
        ("receipts_usd", DoubleType(), "Taxes and other income of the month, in US dollars"),
        ("spending_usd", DoubleType(), "Spending of the month, in US dollars"),
        ("balance_usd", DoubleType(), "Receipts without spending. Below zero: a deficit"),
        ("fiscal_year_to_date_balance_usd", DoubleType(), "Balance since October. In September: the whole year"),
        ("receipts_12m_usd", DoubleType(), "Receipts of the last twelve months, with later corrections"),
        ("spending_12m_usd", DoubleType(), "Spending of the last twelve months, with later corrections"),
        ("balance_12m_usd", DoubleType(), "Balance of the last twelve months. Below zero: a deficit"),
        (
            "interest_share_of_receipts_pct",
            DoubleType(),
            "How much of the receipts of twelve months goes into interest on the debt, in percent",
        ),
    ],
    key=1,
)
FACT_CASH_SCHEMA = _schema(
    [
        ("record_date", DateType(), "Working day"),
        ("cash_usd", DoubleType(), "Money in the Treasury General Account at the end of the day, in US dollars"),
        ("change_1d_usd", DoubleType(), "Change since the working day before, in US dollars"),
        ("change_1y_usd", DoubleType(), "Change since a year before, in US dollars"),
    ],
    key=1,
)


def check(p: dict[str, Any]) -> None:
    if p.get("from_year") is not None and not FIRST_YEAR <= int(p["from_year"]) <= this_year():
        raise ValueError(f"from_year must be from {FIRST_YEAR} to {this_year()}")


def first_years(ctx: StepContext) -> dict[str, int]:
    """The year that was asked for. Without one, everything at first, and later from the year before the newest day."""
    if ctx.params.get("from_year"):
        return dict.fromkeys(source.BUDGET, int(ctx.params["from_year"]))

    def since(table: str, column: str) -> int:
        if ctx.catalog.table_exists(table):
            newest = ctx.sql(f"SELECT max({column}) AS d FROM {_t(table)}")["d"][0].as_py()
            if newest:
                return max(newest.year - 1, FIRST_YEAR)
        return FIRST_YEAR

    return {"budget": since(LINE, "month_end"), "cash": since(CASH, "record_date")}


# ---------------------------------------------------------------------------------------------- steps
def ingest(ctx: StepContext) -> StepOutcome:
    years = first_years(ctx)
    first = min(years.values())
    ensure_namespace(ctx.catalog, "brz_budget", {"comment": f"Bronze: records as delivered. {CREDIT}"})
    tbl = ensure_table(ctx.catalog, BRONZE, BRONZE_SCHEMA, properties={"comment": f"As delivered. {CREDIT}"})
    ctx.log(f"Asking the US Treasury for the budget and the cash since {first}")
    found = dict(source.fetch(get_settings().debt_url, years, tables=source.BUDGET))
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
    ctx.lineage([SOURCE], [BRONZE])
    counts = ", ".join(f"{len(r)} rows of {name}" for name, r in found.items())
    return StepOutcome(rows_in=len(rows), rows_out=len(rows), message=f"since {first}: {counts}")


def refine(ctx: StepContext) -> StepOutcome:
    """Check the new rows of Bronze and put them into Silver, in place of rows with the same key."""
    ensure_namespace(ctx.catalog, "slv_budget", {"comment": f"Silver: checked records. {CREDIT}"})
    tables = {
        ident: ensure_table(ctx.catalog, ident, schema, properties={"comment": f"{what}. {CREDIT}"})
        for ident, schema, what in (
            (LINE, LINE_SCHEMA, "Receipts and spending of the US government by month and line, with the totals"),
            (CASH, CASH_SCHEMA, "The money in the main account of the US government"),
            (REJECTS, REJECTS_SCHEMA, "Rows that were set aside"),
        )
    }
    wm = tables[LINE].properties.get(WATERMARK)
    batch = ctx.sql(f"SELECT * FROM {_t(BRONZE)}" + (f" WHERE _ingested_at > TIMESTAMPTZ '{wm}'" if wm else ""))
    ctx.log(f"{batch.num_rows} new rows in Bronze (watermark={wm})")
    if batch.num_rows == 0:
        return StepOutcome(rows_in=0, rows_out=0, message="no new bronze rows")
    con = duckdb.connect()
    con.register("raw", batch)
    con.execute("CREATE TABLE batch AS SELECT * REPLACE (record::JSON AS record) FROM raw")
    con.execute(f"CREATE TABLE lines AS {LINE_SQL}")
    con.execute(f"CREATE TABLE cash AS {CASH_SQL}")
    bad = con.sql(
        "SELECT 'budget' AS dataset, raw AS record, reason, _batch_id, _ingested_at FROM lines "
        "WHERE reason IS NOT NULL "
        "UNION ALL SELECT 'cash', raw, reason, _batch_id, _ingested_at FROM cash WHERE reason IS NOT NULL"
    ).to_arrow_table()
    good = {
        LINE: con.sql("SELECT * FROM lines WHERE reason IS NULL").to_arrow_table(),
        CASH: con.sql("SELECT * FROM cash WHERE reason IS NULL").to_arrow_table(),
    }
    n = sum(t.num_rows for t in good.values())
    rate = bad.num_rows / max(n + bad.num_rows, 1)
    ok = all(t.num_rows for t in good.values()) and rate < 0.05
    if not ctx.quality(LINE, "less than 5% of the rows set aside", ok, f"{rate:.3%}", "< 5%"):
        raise DataQualityError(f"{bad.num_rows} of {n + bad.num_rows} rows broke a rule: the source may have changed")
    if bad.num_rows:
        tables[REJECTS].append(conform(bad, tables[REJECTS]), snapshot_properties={"olh.run_id": ctx.run_id})
        ctx.log(f"Set {bad.num_rows} rows aside in {REJECTS}", "WARN")
    for ident, keys in ((LINE, ["month_end", "side", "line_key"]), (CASH, ["record_date"])):
        tbl = tables[ident]
        con.register("new", good[ident])
        con.register("before", ctx.sql(f"SELECT * FROM {_t(ident)}"))
        kept = con.sql(f"SELECT * FROM before ANTI JOIN new USING ({', '.join(keys)})").to_arrow_table()
        tbl.overwrite(
            pa.concat_tables([conform(good[ident], tbl), conform(kept, tbl)]).sort_by([(k, "ascending") for k in keys]),
            overwrite_filter=AlwaysTrue(),
            snapshot_properties={"olh.run_id": ctx.run_id},
        )
    # Last: a run that fails before this reads the same Bronze rows again.
    set_properties(ctx.catalog.load_table(LINE), **{WATERMARK: pc.max(batch["_ingested_at"]).as_py().isoformat()})
    ctx.lineage([BRONZE], [LINE, CASH, REJECTS])
    newest = pc.max(good[LINE]["month_end"]).as_py()
    return StepOutcome(
        rows_in=batch.num_rows, rows_out=n, message=f"{n} rows, {bad.num_rows} set aside, newest month {newest}"
    )


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(
        ctx.catalog, "gld_budget", {"comment": f"Gold: receipts, spending and cash of the US government. {CREDIT}"}
    )
    dim, month, total, cash = (
        ensure_table(ctx.catalog, ident, schema, properties={"comment": f"{what}. {CREDIT}"})
        for ident, schema, what in (
            (DIM_LINE, DIM_SCHEMA, "Every tax and every field of spending of the US government, in plain words"),
            (
                FACT_MONTH,
                FACT_MONTH_SCHEMA,
                "Taxes, customs duties and spending of the US government by month and line since 2015, calculated. "
                "Join dim_budget_line on line_key",
            ),
            (
                FACT_TOTAL,
                FACT_TOTAL_SCHEMA,
                "Receipts, spending and the deficit of the US government by month since 2015, calculated",
            ),
            (FACT_CASH, FACT_CASH_SCHEMA, "Money in the main account of the US government by day since 2005"),
        )
    )
    con = duckdb.connect()
    con.register("lines", ctx.sql(f"SELECT * FROM {_t(LINE)}"))
    con.register("cash", ctx.sql(f"SELECT * FROM {_t(CASH)}"))
    con.register("known", pa.table({k: list(v) for k, v in _known().items()}))
    off, gaps = con.execute(SUM_SQL).fetchall(), con.execute(GAP_SQL).fetchall()
    if not ctx.quality(
        FACT_MONTH,
        "the lines add up to the Treasury's total",
        not off,
        ", ".join(f"{m} {side}: {a or 0:.0f} and {b or 0:.0f}" for m, side, a, b in off[:3]) or "all",
        "to 1000 dollars",
    ):
        raise DataQualityError("the lines of the budget and its totals do not fit together")
    # A warning only: the rest is right, and a load of the whole history can fill the gap.
    ctx.quality(
        FACT_MONTH,
        "no month is missing",
        not gaps,
        ", ".join(f"{a} to {b}" for a, b in gaps[:3]) or "none",
        "none",
        warn_only=True,
    )
    lines = con.sql(f"{DIM_SQL} ORDER BY side, line_key").to_arrow_table()
    by_month = con.sql(f"{MONTH_FACT_SQL} ORDER BY r.month_end, r.line_key").to_arrow_table()
    totals = con.sql(f"{TOTAL_FACT_SQL} ORDER BY r.month_end").to_arrow_table()
    by_day = con.sql(f"{CASH_FACT_SQL} ORDER BY o.record_date").to_arrow_table()
    validate(ctx, FACT_MONTH, BUDGET_MONTH_CONTRACT, by_month)
    validate(ctx, FACT_TOTAL, BUDGET_TOTAL_CONTRACT, totals)
    validate(ctx, FACT_CASH, CASH_CONTRACT, by_day)
    # Only after every check: a run that fails leaves Gold as it was. The dimension goes first, so that no fact is
    # without its line in between.
    for tbl, data in ((dim, lines), (month, by_month), (total, totals), (cash, by_day)):
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([LINE, CASH], [DIM_LINE, FACT_MONTH, FACT_TOTAL, FACT_CASH])
    return StepOutcome(
        rows_in=con.execute("SELECT count(*) FROM lines").fetchall()[0][0],
        rows_out=by_month.num_rows,
        snapshot_id=ctx.catalog.load_table(FACT_MONTH).current_snapshot().snapshot_id,
        message=f"{totals.num_rows} months, {lines.num_rows} lines, {by_day.num_rows} days of cash",
    )


def _known() -> dict[str, tuple[str, ...]]:
    keys, about = zip(*LINES.items(), strict=True)
    groups, meanings = zip(*about, strict=True)
    return {"line_key": keys, "line_group": groups, "meaning": meanings}


pipeline = Pipeline(
    name="budget_medallion",
    title="US government budget: Bronze → Silver → Gold",
    description="Loads what the US government earns and spends from the US Treasury, for each month since 2015, and "
    "the money in its account on each working day since 2005, and builds a dimension of taxes and fields of spending, "
    "the amounts with their changes, and the deficit in Gold.",
    domain="debt",
    example="How much did the US government earn with customs duties in the last twelve months?",
    refresh=Refresh("10 22 * * 1-5", params={"from_year": None}),
    headlines=(
        Headline(
            "US customs duties in twelve months",
            "gld_budget.fct_budget_month",
            "last_12m_usd",
            "month_end",
            "USD",
            "line_key = 'customs_duties'",
        ),
        Headline(
            "Budget balance of the USA in twelve months",
            "gld_budget.fct_budget_total_month",
            "balance_12m_usd",
            "month_end",
            "USD",
        ),
    ),
    joins=(Join(FACT_MONTH, DIM_LINE, "line_key"),),
    topics=(
        "government budget",
        "federal budget",
        "us budget",
        "budget deficit",
        "federal deficit",
        "government spending",
        "federal spending",
        "government revenue",
        "tax revenue",
        "income tax",
        "customs duties",
        "tariff revenue",
        "treasury general account",
    ),
    params=[
        Param(
            "from_year",
            "integer",
            None,
            "First year to load, from 2005. Empty: everything on the first run, later the last two years",
        ),
    ],
    steps=[
        Step("ingest", "Download the budget and the cash and append them", ingest, [SOURCE], [BRONZE]),
        Step("refine", "Check each row, set bad ones aside", refine, [BRONZE], [LINE, CASH, REJECTS]),
        Step(
            "build_gold",
            "Build the lines of the budget, the months, the deficit and the cash",
            build_gold,
            [LINE, CASH],
            [DIM_LINE, FACT_MONTH, FACT_TOTAL, FACT_CASH],
        ),
    ],
    validate=check,
)
