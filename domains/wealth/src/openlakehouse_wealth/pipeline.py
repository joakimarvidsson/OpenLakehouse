"""Who owns the wealth of US households: Distributional Financial Accounts → Bronze → Silver → Gold (ADR-0244).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_wealth.figures_raw``         each figure of the files of the Federal Reserve, as delivered
* ``slv_wealth.figure``              typed, in dollars and households, with the last day of the quarter
* ``gld_wealth.dim_group``           groups of households by wealth, income, age, generation, education and race
* ``gld_wealth.dim_item``            what people own and owe
* ``gld_wealth.fct_group``           one row for each group: its wealth now, its share, and how it was in 1989
* ``gld_wealth.fct_group_quarter``   wealth, assets, debts and shares of each group by quarter since 1989
* ``gld_wealth.fct_holding_quarter`` homes, stocks, pensions, mortgages and so on of each group by quarter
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
    Pipeline,
    Refresh,
    Step,
    StepContext,
    StepOutcome,
)
from openlakehouse.pipelines.download import client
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

from . import names, rules, source
from . import transforms as sql

RAW, SILVER = "brz_wealth.figures_raw", "slv_wealth.figure"
GROUP, ITEM, SUMMARY = "gld_wealth.dim_group", "gld_wealth.dim_item", "gld_wealth.fct_group"
QUARTER, HOLDING = "gld_wealth.fct_group_quarter", "gld_wealth.fct_holding_quarter"
SOURCE = "https://www.federalreserve.gov/releases/z1/dataviz/dfa/"
CREDIT = (
    "Source: Board of Governors of the Federal Reserve System, Distributional Financial Accounts, public domain. "
    "Shares and sums are worked out here. Dollars of the time, without inflation taken out"
)
TOLERANCE = 0.0001  # share by which the parts may miss their sum, because the source rounds to millions

Column = tuple[str, Any, str]
_TEXT, _INT, _LONG, _NUM, _YES = StringType(), IntegerType(), LongType(), DoubleType(), BooleanType()
_DAY = DateType()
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
        ("file", _TEXT, "File of the archive it came from"),
        ("grouping", _TEXT, "What the households are grouped by"),
        ("quarter", _TEXT, "Quarter, such as 2026:Q3"),
        ("category", _TEXT, "Group of households, as delivered"),
        ("measure", _TEXT, "Column of the file"),
        ("value", _TEXT, "Value, as delivered: millions of dollars, households, or dollars"),
        ("digest", _TEXT, "SHA-256 of the archive. It is read again when this changes"),
        *_META,
    ]
)
SILVER_SCHEMA = _schema(
    [
        ("group_code", _TEXT, "Group of households, as the source writes it"),
        ("measure", _TEXT, "What is measured, as the source calls it"),
        ("quarter_end", _DAY, "Last day of the quarter"),
        ("grouping", _TEXT, "What the households are grouped by"),
        ("amount", _NUM, "US dollars, or the number of households"),
        *_META,
    ],
    key=3,
)
_CODE: Column = ("group_code", _TEXT, "Group of households. Joins to dim_group")
_GROUPING: Column = (
    "grouping",
    _TEXT,
    "What households are grouped by: all, wealth, income, age, generation, education or race. Filter on one: each "
    "grouping has all households. In wealth, Top 1% and Top 10% overlap with the others",
)
_NAME: Column = ("group_name", _TEXT, "Name, such as Top 1%, Bottom 50%, Millennials and younger, or All households")
_QUARTER: Column = ("quarter_end", _DAY, "Last day of the quarter")
_HOUSEHOLDS: Column = ("households", _LONG, "Households in the group")
_OF_HOUSEHOLDS: Column = ("share_of_households_pct", _NUM, "% of all US households")
_WORTH: Column = ("net_worth_usd", _NUM, "Wealth: all that the group owns without its debts, US dollars")
_SHARE: Column = ("share_of_net_worth_pct", _NUM, "% of the wealth of all US households")
_EACH: Column = (
    "net_worth_per_household_usd",
    _NUM,
    "Wealth per household, a mean. Not the median, and not what one needs to be in the group. US dollars",
)
_YEAR_AGO: Column = ("net_worth_change_1y_pct", _NUM, "Wealth compared with a year before, %")
_ASSETS: Column = ("assets_usd", _NUM, "All that the group owns, US dollars")
_DEBTS: Column = ("debts_usd", _NUM, "All that the group owes, US dollars")
_LEVERAGE: Column = ("debts_of_assets_pct", _NUM, "Debts, % of assets")
_STOCKS: Column = (
    "share_of_all_stocks_pct",
    _NUM,
    "% of the stocks and mutual funds of all households, without those in pension plans",
)
# Table: columns, how many are the key, comment, contract
GOLD: dict[str, tuple[Schema, str, Any]] = {
    ident: (_schema(columns, key), f"{comment}. {CREDIT}", contract)
    for ident, columns, key, comment, contract in (
        (
            GROUP,
            [
                ("group_code", _TEXT, "Code of the group"),
                _GROUPING,
                _NAME,
                ("sort_order", _INT, "To sort the groups of a grouping"),
                ("is_combined", _YES, "Several groups of the source together. Leave them out to add groups up"),
                ("about", _TEXT, "Who is in it"),
            ],
            1,
            "Groups of US households by wealth, income, age, generation, education and race",
            rules.GROUP,
        ),
        (
            ITEM,
            [
                ("item_code", _TEXT, "Code, such as stocks"),
                ("item", _TEXT, "Name, such as Stocks and funds"),
                ("kind", _TEXT, "asset or debt"),
                ("sort_order", _INT, "To sort"),
                ("about", _TEXT, "What is in it"),
                ("name_at_source", _TEXT, "Name in the files of the Federal Reserve"),
            ],
            1,
            "What US households own (assets) and owe (debts), without overlap",
            rules.ITEM,
        ),
        (
            SUMMARY,
            [
                _CODE,
                _GROUPING,
                _NAME,
                ("quarter_end", _DAY, "Last day of the newest quarter, which all figures are of"),
                _HOUSEHOLDS,
                _OF_HOUSEHOLDS,
                _WORTH,
                _SHARE,
                _EACH,
                _YEAR_AGO,
                _ASSETS,
                _DEBTS,
                _LEVERAGE,
                _STOCKS,
                ("largest_asset", _TEXT, "What most of its assets are, such as Homes"),
                ("largest_asset_pct", _NUM, "This, % of its assets"),
                (
                    "minimum_to_be_in_it_usd",
                    _NUM,
                    "How much one needs to be in the group: the least wealth (grouping wealth) or yearly income "
                    "(grouping income) of a household in it, US dollars. Empty: no limit",
                ),
                (
                    "minimum_quarter",
                    _DAY,
                    "Quarter of minimum_to_be_in_it_usd: that of the newest survey, every three years",
                ),
                ("first_quarter", _DAY, "First quarter with the group: 1989, later for Millennials"),
                ("share_of_net_worth_first_pct", _NUM, "% of all wealth in first_quarter"),
                ("share_change_points", _NUM, "Change of its share of all wealth since first_quarter, in points"),
                ("net_worth_per_household_first_usd", _NUM, "Wealth per household in first_quarter, US dollars"),
            ],
            1,
            "Who owns the wealth of the USA now, one row for each group of households: the top 1%, the bottom 50%, "
            "generations, ages, incomes, education and race, how rich one must be to belong to the top, and how it was "
            "in 1989. To compare groups, start here",
            rules.SUMMARY,
        ),
        (
            QUARTER,
            [
                _CODE,
                _QUARTER,
                ("year", _INT, "Year"),
                ("quarter", _INT, "Quarter, 1 to 4"),
                _GROUPING,
                _NAME,
                _HOUSEHOLDS,
                _OF_HOUSEHOLDS,
                _WORTH,
                _SHARE,
                _EACH,
                _YEAR_AGO,
                _ASSETS,
                _DEBTS,
                _LEVERAGE,
                ("homes_usd", _NUM, "Homes that the owners live in, US dollars"),
                ("stocks_usd", _NUM, "Stocks and mutual funds, without those in pension plans, US dollars"),
                _STOCKS,
                ("mortgages_usd", _NUM, "Home mortgages, US dollars"),
                ("consumer_credit_usd", _NUM, "Credit cards, student loans and car loans, US dollars"),
                ("is_newest", _YES, "The newest quarter"),
            ],
            2,
            "Wealth, assets and debts of groups of US households in each quarter since 1989, and their shares of all "
            "wealth. For the inequality of wealth over time",
            rules.QUARTER,
        ),
        (
            HOLDING,
            [
                _CODE,
                ("item_code", _TEXT, "What they own or owe. Joins to dim_item"),
                _QUARTER,
                _GROUPING,
                _NAME,
                ("item", _TEXT, "Name, such as Homes, Stocks and funds, or Home mortgages"),
                ("kind", _TEXT, "asset or debt"),
                ("value_usd", _NUM, "Value, US dollars"),
                ("per_household_usd", _NUM, "Value per household, a mean, US dollars"),
                ("pct_of_group", _NUM, "% of the assets of the group, for a debt % of its debts"),
                ("share_of_all_pct", _NUM, "% of what all US households have of it"),
            ],
            3,
            "What each group of US households owns and owes in each quarter since 1989: homes, stocks, private "
            "businesses, pensions, deposits, mortgages, consumer credit",
            rules.HOLDING,
        ),
    )
}


# ---------------------------------------------------------------------------------------------- steps
def _stamped(rows: pa.Table, run: str) -> pa.Table:
    now = pa.scalar(dt.datetime.now(dt.UTC), pa.timestamp("us", tz="UTC"))
    for name, value in (("_batch_id", run), ("_ingested_at", now)):
        rows = rows.append_column(name, pa.repeat(value, rows.num_rows))
    return rows


def ingest(ctx: StepContext, transport: Any = None, wait_s: float = 1.0) -> StepOutcome:
    ensure_namespace(ctx.catalog, "brz_wealth", {"comment": f"Bronze: wealth of households, as delivered. {CREDIT}"})
    comment = f"Each figure of the files, as delivered. {CREDIT}"
    tbl = ensure_table(ctx.catalog, RAW, RAW_SCHEMA, properties={"comment": comment})
    with client(transport) as http:
        archive = source.download(http, get_settings().wealth_url, wait_s)
    ctx.lineage([SOURCE], [RAW])
    known = [r["digest"] for r in ctx.sql(f"SELECT DISTINCT digest FROM {_t(RAW)}").to_pylist()]  # noqa: S608
    if known == [archive.digest]:
        return StepOutcome(rows_in=0, rows_out=0, message="The newest figures are here already")
    rows = source.rows(archive)
    marked = rows.append_column("digest", pa.repeat(archive.digest, rows.num_rows))
    tbl.overwrite(conform(_stamped(marked, ctx.run_id), tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    return StepOutcome(rows_in=rows.num_rows, rows_out=rows.num_rows, message=f"{rows.num_rows:,} figures")


def _read(ctx: StepContext) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.register("raw", ctx.sql(f"SELECT grouping, quarter, category, measure, value FROM {_t(RAW)}"))  # noqa: S608
    con.execute(f"CREATE TABLE typed AS {sql.TYPED_SQL}")
    groups, items = names.GROUPS, names.ITEMS
    con.register(
        "groups",
        pa.table(
            {
                "group_code": [g.code for g in groups],
                "grouping": [g.grouping for g in groups],
                "group_name": [g.name for g in groups],
                "sort_order": pa.array(range(1, len(groups) + 1), pa.int32()),
                "is_combined": [bool(g.parts) for g in groups],
                "about": [g.about for g in groups],
            }
        ),
    )
    parts = [(g.code, part) for g in groups for part in (g.parts or (g.code,))]
    con.register("parts", pa.table({"group_code": [g for g, _ in parts], "part": [p for _, p in parts]}))
    con.register(
        "items",
        pa.table(
            {
                "item_code": [i.code for i in items],
                "item": [i.name for i in items],
                "kind": [i.kind for i in items],
                "sort_order": pa.array(range(1, len(items) + 1), pa.int32()),
                "about": [i.about for i in items],
                "measure": [i.measure for i in items],
            }
        ),
    )
    con.execute(sql.WIDE_SQL)
    return con


def _apart(con: duckdb.DuckDBPyConnection) -> tuple[float | None, float | None]:
    """By which share the groups of a grouping miss all households, and the items the assets, debts and net worth."""
    ((groupings,),) = con.sql(
        "SELECT max(high / low - 1) FROM (SELECT quarter_end, max(worth) AS high, min(worth) AS low FROM (SELECT "
        "quarter_end, grouping, sum(amount) AS worth FROM typed WHERE measure = 'Net worth' GROUP BY ALL) GROUP BY 1)"
    ).fetchall()
    ((items,),) = con.sql(
        "WITH s AS (SELECT group_code, quarter_end, sum(amount) FILTER (kind = 'asset') AS a, "
        "sum(amount) FILTER (kind = 'debt') AS d FROM typed JOIN items USING (measure) GROUP BY ALL), "
        "t AS (SELECT group_code, quarter_end, max(amount) FILTER (measure = 'Assets') AS a, max(amount) FILTER "
        "(measure = 'Liabilities') AS d, max(amount) FILTER (measure = 'Net worth') AS n FROM typed GROUP BY ALL) "
        "SELECT max(greatest(abs(s.a - t.a), abs(s.d - t.d), abs(t.a - t.d - t.n)) / t.a) "
        "FROM s JOIN t USING (group_code, quarter_end) WHERE t.a > 0"
    ).fetchall()
    return groupings, items


def refine(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "slv_wealth", {"comment": f"Silver: wealth of households, typed. {CREDIT}"})
    comment = f"Each figure by group and quarter. {CREDIT}"
    tbl = ensure_table(ctx.catalog, SILVER, SILVER_SCHEMA, properties={"comment": comment})
    con = _read(ctx)
    groupings, items = _apart(con)
    ((unread,),) = con.sql(
        "SELECT count(*) FROM raw WHERE value <> '' AND try_cast(value AS DOUBLE) IS NULL"
    ).fetchall()
    known = {g.code for g in names.GROUPS if not g.parts}
    there = {c for (c,) in con.sql("SELECT DISTINCT group_code FROM typed").fetchall()}
    other = ", ".join(sorted(known ^ there))
    ((gaps,),) = con.sql(
        "SELECT count(*) FROM (SELECT group_code FROM typed GROUP BY 1 HAVING count(DISTINCT quarter_end) <> "
        "(SELECT date_diff('quarter', min(quarter_end), max(quarter_end)) + 1 FROM typed))"
    ).fetchall()
    checks = [
        ctx.quality(SILVER, "every figure is a number", unread == 0, unread, 0),
        ctx.quality(SILVER, "the groups are the known ones", not other, other or 0, 0),
        ctx.quality(SILVER, "no quarter is missing", gaps == 0, gaps, 0),
        ctx.quality(
            SILVER,
            "every grouping has the same wealth together",
            groupings is not None and groupings <= TOLERANCE,
            groupings,
            TOLERANCE,
        ),
        ctx.quality(
            SILVER,
            "the items together are all assets and debts",
            items is not None and items <= TOLERANCE,
            items,
            TOLERANCE,
        ),
    ]
    if not all(checks):
        raise DataQualityError(
            f"{unread} figures are no numbers, {gaps} groups lack a quarter, groups that are not known or missing: "
            f"{other or 'none'}, the groupings differ by a share of {groupings}, and the items by {items}"
        )
    rows = con.sql("SELECT * FROM typed WHERE amount IS NOT NULL ORDER BY ALL").to_arrow_table()
    tbl.overwrite(conform(_stamped(rows, ctx.run_id), tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([RAW], [SILVER])
    return StepOutcome(rows_in=rows.num_rows, rows_out=rows.num_rows, message=f"{rows.num_rows:,} figures")


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_wealth", {"comment": f"Gold: who owns the wealth of the USA. {CREDIT}"})
    con = _read(ctx)
    con.execute(f"CREATE TABLE holdings AS {sql.HOLDING_SQL}")
    con.execute(f"CREATE TABLE quarters AS {sql.QUARTER_SQL}")
    queries = {
        GROUP: "SELECT * FROM groups",
        ITEM: "SELECT * EXCLUDE (measure), measure AS name_at_source FROM items",
        SUMMARY: sql.SUMMARY_SQL,
        QUARTER: "SELECT * FROM quarters",
        HOLDING: "SELECT * FROM holdings",
    }
    ready = {ident: con.sql(query).to_arrow_table() for ident, query in queries.items()}
    # Everything is checked before the first table changes.
    for ident, data in ready.items():
        validate(ctx, ident, GOLD[ident][2], data)
    for ident, data in ready.items():
        schema, comment, _ = GOLD[ident]
        tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": comment})
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([RAW], list(GOLD))
    ((top, bottom, day),) = con.sql(
        "SELECT max(share_of_net_worth_pct) FILTER (group_code = 'Top1'), "
        "max(share_of_net_worth_pct) FILTER (group_code = 'Bottom50'), max(quarter_end) FROM quarters WHERE is_newest"
    ).fetchall()
    n = sum(data.num_rows for data in ready.values())
    return StepOutcome(
        rows_in=n,
        rows_out=n,
        snapshot_id=ctx.catalog.load_table(QUARTER).current_snapshot().snapshot_id,
        message=f"{day}: the top 1% own {top:.1f}% of the wealth, the bottom 50% {bottom:.1f}%",
    )


pipeline = Pipeline(
    name="wealth_medallion",
    title="Who owns the wealth of the USA: Bronze → Silver → Gold",
    description="Loads the Distributional Financial Accounts of the Federal Reserve: wealth, homes, stocks, pensions "
    "and debts of US households in each quarter since 1989, by wealth (top 0.1%, top 1%, bottom 50%), income, age, "
    "generation, education and race. Builds dimensions of groups and of what people own, one row for each group now "
    "and in 1989, and tables by quarter in Gold.",
    domain="wealth",
    example="How much of the wealth of the USA do the top 1% own?",
    refresh=Refresh("20 9 * * 2"),
    joins=(
        *(Join(t, GROUP, "group_code") for t in (SUMMARY, QUARTER, HOLDING)),
        Join(HOLDING, ITEM, "item_code"),
    ),
    topics=(
        "top 1%",
        "top 1 percent",
        "top 0.1%",
        "top 10%",
        "bottom 50%",
        "bottom half",
        "richest 1%",
        "richest households",
        "richest families",
        "richest people",
        "richest americans",
        "how rich",
        "wealthiest",
        "wealth inequality",
        "wealth of households",
        "household wealth",
        "distribution of wealth",
        "net worth",
        "millennials",
        "baby boomers",
        "boomers",
        "generation x",
        "who owns stocks",
        "who owns the stock",
        "own stocks",
    ),
    steps=[
        Step("ingest", "Download the newest figures", ingest, [SOURCE], [RAW]),
        Step("refine", "Type and check them", refine, [RAW], [SILVER]),
        Step("gold", "Shares, groups and holdings", build_gold, [RAW], list(GOLD)),
    ],
)
