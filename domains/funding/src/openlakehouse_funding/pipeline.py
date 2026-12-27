"""Funding medallion pipeline: hedge funds, the repo market and money market funds of the United States, from the Office
of Financial Research (OFR) → Bronze → Silver → Gold (ADR-0158). Only sums over many funds: no single fund is named.

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_funding.series_raw``          every series of the OFR as delivered, with its description
* ``slv_funding.observations``        one number for each series and day, final ones instead of preliminary ones
* ``gld_funding.dim_strategy``        what hedge funds do, in plain words
* ``gld_funding.dim_repo_market``     the parts of the repo market
* ``gld_funding.fct_strategy_quarter``, ``fct_exposure_quarter``, ``fct_lender_quarter``, ``fct_investor_quarter``,
  ``fct_stress_quarter``, ``fct_repo_day`` and ``fct_money_fund_month``
"""

from __future__ import annotations

import datetime as dt
import json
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

from . import names, rules, source, transforms

BRONZE = "brz_funding.series_raw"
SILVER = "slv_funding.observations"
DIM_STRATEGY = "gld_funding.dim_strategy"
DIM_MARKET = "gld_funding.dim_repo_market"
STRATEGY = "gld_funding.fct_strategy_quarter"
EXPOSURE = "gld_funding.fct_exposure_quarter"
LENDER = "gld_funding.fct_lender_quarter"
INVESTOR = "gld_funding.fct_investor_quarter"
STRESS = "gld_funding.fct_stress_quarter"
REPO = "gld_funding.fct_repo_day"
MONEY_FUND = "gld_funding.fct_money_fund_month"
SOURCE = "https://www.financialresearch.gov"
CREDIT = "Source: US Office of Financial Research, Hedge Fund Monitor and Short-term Funding Monitor"
MAX_OFF_PCT = 1.0  # the shares of investors are rounded

Column = tuple[str, Any, str]
_META: list[Column] = [
    ("_batch_id", StringType(), "Pipeline run that loaded it"),
    ("_ingested_at", TimestamptzType(), "When it was loaded (UTC)"),
]
_QUARTER: Column = ("quarter_end", DateType(), "Last day of the quarter")


def _schema(columns: list[Column], key: int = 0) -> Schema:
    """The first ``key`` columns are required and identify a row."""
    return Schema(
        *[NestedField(i, name, kind, required=i <= key, doc=doc) for i, (name, kind, doc) in enumerate(columns, 1)],
        identifier_field_ids=list(range(1, key + 1)),
    )


BRONZE_SCHEMA = _schema(
    [
        ("dataset", StringType(), "fpf (hedge funds), repo or mmf (money market funds)"),
        ("mnemonic", StringType(), "Name of the series at the OFR, such as FPF-ALLQHF_NAV_SUM"),
        ("name", StringType(), "What it is, in the OFR's words"),
        ("notes", StringType(), "How it is made, in the OFR's words"),
        ("unit", StringType(), "Unit as delivered"),
        ("observations", IntegerType(), "Days or quarters, with those that the OFR leaves empty"),
        ("answer", StringType(), "Days and values as delivered, as JSON"),
        ("_source", StringType(), CREDIT),
        *_META,
    ],
    key=2,
)
SILVER_SCHEMA = _schema(
    [
        ("dataset", StringType(), "fpf (hedge funds), repo or mmf (money market funds)"),
        ("code", StringType(), "Name of the series without the mark for preliminary or final"),
        ("day", DateType(), "Day, or last day of the quarter or month"),
        ("value", DoubleType(), "The number, in the unit of the series"),
        ("is_final", BooleanType(), "False: a preliminary number of the repo market, which can still change"),
    ],
    key=3,
)
_LARGE = "Large US hedge funds only, from the form PF that they file with the SEC, summed up by the OFR"
GOLD: dict[str, tuple[Schema, str]] = {
    DIM_STRATEGY: (
        _schema(
            [
                (
                    "strategy_key",
                    StringType(),
                    "The key that fct_strategy_quarter joins to, such as macro. all: together",
                ),
                ("strategy", StringType(), "Name, such as Relative value"),
                ("meaning", StringType(), "What such funds do, in plain words"),
            ],
            key=1,
        ),
        "Strategies of hedge funds, in plain words",
    ),
    DIM_MARKET: (
        _schema(
            [
                ("market_key", StringType(), "The key that fct_repo_day joins to: triparty, dvp or gcf"),
                ("market", StringType(), "Name, such as Tri-party"),
                ("meaning", StringType(), "Who lends to whom, in plain words"),
            ],
            key=1,
        ),
        "Parts of the US repo market, where cash is lent against securities, mostly for one night",
    ),
    STRATEGY: (
        _schema(
            [
                ("strategy_key", StringType(), "Strategy: joins to dim_strategy. all is the sum of the others"),
                _QUARTER,
                ("funds", LongType(), "How many large hedge funds"),
                (
                    "gross_assets_usd",
                    DoubleType(),
                    "What they own, also with borrowed money, US dollars. Never add quarters",
                ),
                ("net_assets_usd", DoubleType(), "Money of their investors, US dollars. Never add quarters"),
                ("borrowing_usd", DoubleType(), "Borrowed money, US dollars. Never add quarters"),
                ("exposure_usd", DoubleType(), "All bets, long and short, with derivatives, US dollars"),
                ("leverage", DoubleType(), "Gross assets for each dollar of the investors: 1 is no debt"),
                ("exposure_ratio", DoubleType(), "All bets for each dollar of the investors"),
                ("gross_return_pct", DoubleType(), "Return of the quarter before fees, %. Below zero: a loss"),
                ("net_return_pct", DoubleType(), "Return of the quarter after fees, %. Below zero: a loss"),
                ("cash_pct", DoubleType(), "Free cash, % of net assets"),
                ("net_assets_change_1y_pct", DoubleType(), "Net assets compared with a year before, %"),
            ],
            key=2,
        ),
        f"US hedge funds by strategy and quarter: number, assets, debt, leverage and returns since 2013. {_LARGE}. "
        "strategy_key = 'all' has all of them: leave it out when you add up. Join dim_strategy on strategy_key",
    ),
    EXPOSURE: (
        _schema(
            [
                ("asset_class", StringType(), "What they bet on, such as Shares or US government debt"),
                _QUARTER,
                ("long_usd", DoubleType(), "Bets that it rises, US dollars"),
                ("short_usd", DoubleType(), "Bets that it falls, US dollars"),
                ("net_usd", DoubleType(), "Long minus short, US dollars. Below zero: more bets that it falls"),
                ("exposure_usd", DoubleType(), "Long plus short, US dollars. Never add quarters"),
                ("share_pct", DoubleType(), "Part of all bets, %"),
                ("top_10_funds_pct", DoubleType(), "Part that the ten largest funds have, %"),
            ],
            key=2,
        ),
        f"What US hedge funds bet on by asset class and quarter, long and short, with derivatives. {_LARGE}",
    ),
    LENDER: (
        _schema(
            [
                ("lender", StringType(), "Prime brokers, Repo or Other loans with collateral"),
                _QUARTER,
                ("borrowing_usd", DoubleType(), "Borrowed money, US dollars. Never add quarters"),
                ("share_pct", DoubleType(), "Part of all borrowed money, %"),
            ],
            key=2,
        ),
        f"Where US hedge funds borrow, by quarter. {_LARGE}",
    ),
    INVESTOR: (
        _schema(
            [
                ("investor", StringType(), "Kind of investor, such as Pension funds"),
                _QUARTER,
                ("share_pct", DoubleType(), "Part of the net assets of hedge funds, %"),
            ],
            key=2,
        ),
        f"Whose money US hedge funds invest, by quarter. {_LARGE}",
    ),
    STRESS: (
        _schema(
            [
                ("scenario", StringType(), "What happens in the markets, such as Shares fall 20%"),
                _QUARTER,
                ("middle_fund_pct", DoubleType(), "Change of net assets of the fund in the middle, %"),
                ("worst_20th_pct", DoubleType(), "One in twenty funds loses more than this, % of net assets"),
            ],
            key=2,
        ),
        f"What US hedge funds say they would lose when markets move, by quarter. {_LARGE}",
    ),
    REPO: (
        _schema(
            [
                ("market_key", StringType(), "Part of the market: joins to dim_repo_market"),
                ("kind", StringType(), "total, collateral or term. Choose one: each adds up to the same total"),
                ("part", StringType(), "All, or the collateral or term, such as US Treasuries or Overnight"),
                ("day", DateType(), "Trading day"),
                ("rate_pct", DoubleType(), "Interest rate a year, average weighted by volume, %"),
                ("volume_usd", DoubleType(), "Lent on that day, US dollars. Never add days: most is lent again"),
                ("is_final", BooleanType(), "False: preliminary, can still change"),
            ],
            key=4,
        ),
        "The US repo market by day: rates and volumes since 2014 (tri-party) and 2018 (cleared by FICC), where hedge "
        "funds and dealers borrow cash for a night. Filter kind = 'total' for one row a day and market. Empty where "
        "too few traded. Join dim_repo_market on market_key",
    ),
    MONEY_FUND: (
        _schema(
            [
                (
                    "asset",
                    StringType(),
                    "What they hold: US Treasuries, Repo, Agency bonds, Bank deposits and paper, others",
                ),
                ("month_end", DateType(), "Last day of the month"),
                ("amount_usd", DoubleType(), "Value, US dollars. Never add months"),
                ("share_pct", DoubleType(), "Part of all assets, %"),
                ("change_1y_pct", DoubleType(), "Compared with a year before, %"),
            ],
            key=2,
        ),
        "What US money market funds hold by month since 2010. The sum of a month is the size of all of them",
    ),
}


def _t(ident: str) -> str:
    return f"lakehouse.{ident}"


# ---------------------------------------------------------------------------------------------- steps
def ingest(ctx: StepContext) -> StepOutcome:
    """The OFR delivers each series from its first day, so the newest answer replaces the one before. Earlier ones stay
    in the history of the table."""
    ensure_namespace(ctx.catalog, "brz_funding", {"comment": f"Bronze: series as delivered. {CREDIT}"})
    tbl = ensure_table(ctx.catalog, BRONZE, BRONZE_SCHEMA, properties={"comment": f"As delivered. {CREDIT}"})
    found: list[source.Series] = []
    with source.client() as http:
        for name in source.DATASETS:
            series = source.dataset(http, get_settings().funding_url, name)
            ctx.log(f"{name}: {len(series)} series")
            if not ctx.quality(BRONZE, f"the OFR delivers {name}", len(series) > 0, len(series), "> 0"):
                raise DataQualityError(f"the OFR has no series of {name}")
            found += series
    n = len(found)
    data = pa.table(
        {
            "dataset": [s.dataset for s in found],
            "mnemonic": [s.mnemonic for s in found],
            "name": [s.name for s in found],
            "notes": [s.notes for s in found],
            "unit": [s.unit for s in found],
            "observations": pa.array([len(s.values) for s in found], pa.int32()),
            "answer": [json.dumps(s.values) for s in found],
            "_source": [SOURCE] * n,
            "_batch_id": [ctx.run_id] * n,
            "_ingested_at": pa.array([dt.datetime.now(dt.UTC)] * n, pa.timestamp("us", tz="UTC")),
        }
    )
    tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SOURCE], [BRONZE])
    return StepOutcome(rows_in=n, rows_out=n, message=f"{n} series")


def _names(con: duckdb.DuckDBPyConnection) -> None:
    """The names of ``names.py`` as tables, for the SQL."""
    tables: dict[str, tuple[list[str], list[tuple[str, ...]]]] = {
        "strategies": (["strategy_key", "code", "strategy", "meaning"], list(names.STRATEGIES)),
        "asset_classes": (["code", "asset_class"], list(names.ASSET_CLASSES)),
        "lenders": (["code", "lender"], list(names.LENDERS)),
        "investors": (["code", "investor"], list(names.INVESTORS)),
        "stress": (["code", "scenario"], list(names.STRESS)),
        "markets": (["market_key", "code", "market", "meaning"], list(names.REPO_MARKETS)),
        "parts": (["kind", "code", "part"], [(k, c, p) for k, codes, p in names.REPO_PARTS for c in codes]),
        "fund_assets": (["code", "asset"], list(names.MONEY_FUND_ASSETS)),
    }
    for name, (columns, rows) in tables.items():
        con.register(name, pa.Table.from_pylist([dict(zip(columns, r, strict=True)) for r in rows]))


def refine(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "slv_funding", {"comment": f"Silver: one number a day and series. {CREDIT}"})
    tbl = ensure_table(ctx.catalog, SILVER, SILVER_SCHEMA, properties={"comment": f"Checked numbers. {CREDIT}"})
    raw = ctx.sql(f"SELECT dataset, mnemonic, answer FROM {_t(BRONZE)}").to_pylist()
    dataset, mnemonic, days, values = [], [], [], []
    for r in raw:
        for day, value in json.loads(r["answer"]):
            dataset.append(r["dataset"])
            mnemonic.append(r["mnemonic"])
            days.append(dt.date.fromisoformat(day[:10]))
            values.append(value)
    con = duckdb.connect()
    con.register("long", pa.table({"dataset": dataset, "mnemonic": mnemonic, "day": days, "value": values}))
    con.execute(f"CREATE TABLE v AS {transforms.OBSERVATIONS_SQL}")
    _names(con)
    off = con.execute(transforms.SUMS_SQL).fetchall()
    checks = [
        ctx.quality(SILVER, f"parts add up: {what}", worst <= MAX_OFF_PCT, f"{worst:.2f}% off", f"<= {MAX_OFF_PCT}%")
        for what, _, worst in off
    ]
    missing = 5 - len(off)
    checks.append(ctx.quality(SILVER, "every total is there", not missing, f"{missing} missing", "0 missing"))
    if not all(checks):
        raise DataQualityError("the numbers of the OFR do not add up: its series may have changed")
    data = con.sql("SELECT * FROM v ORDER BY dataset, code, day").to_arrow_table()
    tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([BRONZE], [SILVER])
    return StepOutcome(
        rows_in=len(days), rows_out=data.num_rows, message=f"{data.num_rows} numbers of {len(raw)} series"
    )


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_funding", {"comment": f"Gold: hedge funds and funding markets. {CREDIT}"})
    con = duckdb.connect()
    silver = ctx.sql(f"SELECT * FROM {_t(SILVER)}")
    con.register("v", silver)
    _names(con)
    strategies = [(k, n, m) for k, _, n, m in names.STRATEGIES] + [names.ALL_FUNDS]
    built = {
        DIM_STRATEGY: pa.Table.from_pylist(
            [{"strategy_key": k, "strategy": n, "meaning": m} for k, n, m in strategies]
        ),
        DIM_MARKET: con.sql("SELECT market_key, market, meaning FROM markets").to_arrow_table(),
        STRATEGY: con.sql(transforms.STRATEGY_SQL).to_arrow_table(),
        EXPOSURE: con.sql(transforms.EXPOSURE_SQL).to_arrow_table(),
        LENDER: con.sql(transforms.LENDER_SQL).to_arrow_table(),
        INVESTOR: con.sql(transforms.INVESTOR_SQL).to_arrow_table(),
        STRESS: con.sql(transforms.STRESS_SQL).to_arrow_table(),
        REPO: con.sql(transforms.REPO_SQL).to_arrow_table(),
        MONEY_FUND: con.sql(transforms.MONEY_FUND_SQL).to_arrow_table(),
    }
    for ident, contract in (
        (STRATEGY, rules.STRATEGY_CONTRACT),
        (EXPOSURE, rules.EXPOSURE_CONTRACT),
        (LENDER, rules.LENDER_CONTRACT),
        (INVESTOR, rules.INVESTOR_CONTRACT),
        (STRESS, rules.STRESS_CONTRACT),
        (REPO, rules.REPO_CONTRACT),
        (MONEY_FUND, rules.MONEY_FUND_CONTRACT),
    ):
        if not ctx.quality(ident, "has rows", built[ident].num_rows > 0, built[ident].num_rows, "> 0"):
            raise DataQualityError(f"{ident} would be empty: the names of the OFR may have changed")
        validate(ctx, ident, contract, built[ident])
    # Only after every check: a run that fails leaves Gold as it was. The dimensions go first.
    for ident, data in built.items():
        schema, comment = GOLD[ident]
        tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": f"{comment}. {CREDIT}"})
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SILVER], list(built))
    newest = [
        con.execute(f"SELECT max(day) FROM v WHERE dataset = '{name}'").fetchall()[0][0] for name in source.DATASETS
    ]
    return StepOutcome(
        rows_in=silver.num_rows,
        rows_out=sum(t.num_rows for name, t in built.items() if ".fct_" in name),
        snapshot_id=ctx.catalog.load_table(REPO).current_snapshot().snapshot_id,
        message="hedge funds up to {}, repo up to {}, money market funds up to {}".format(*newest),
    )


pipeline = Pipeline(
    name="funding_medallion",
    title="Hedge funds and funding markets: Bronze → Silver → Gold",
    description="Loads what US hedge funds own, owe, earn and bet on by strategy and quarter since 2013, rates and "
    "volumes of the US repo market by day, and what money market funds hold by month, from the US Office of Financial "
    "Research. Only sums over many funds. Builds dimensions of strategies and repo markets and seven facts in Gold.",
    domain="funding",
    example="Which hedge fund strategy borrows the most for each dollar of its investors?",
    refresh=Refresh("30 22 * * 1-5"),
    headlines=(
        Headline(
            "Debt of US hedge funds",
            "gld_funding.fct_strategy_quarter",
            "borrowing_usd",
            "quarter_end",
            "USD",
            "strategy_key = 'all'",
        ),
        Headline(
            "Overnight rate in the US repo market",
            "gld_funding.fct_repo_day",
            "rate_pct",
            "day",
            "%",
            "market_key = 'dvp' AND part = 'Overnight'",
            digits=2,
        ),
    ),
    joins=(
        Join(STRATEGY, DIM_STRATEGY, "strategy_key"),
        Join(REPO, DIM_MARKET, "market_key"),
    ),
    topics=(
        "hedge fund strategy",
        "hedge fund strategies",
        "hedge funds borrow",
        "debt of hedge funds",
        "leverage of hedge funds",
        "hedge funds lose",
        "repo market",
        "repo rate",
        "repo rates",
        "money market fund",
        "money market funds",
        "prime broker",
        "funding market",
    ),
    steps=[
        Step("ingest", "Load every series of hedge funds, repo and money market funds", ingest, [SOURCE], [BRONZE]),
        Step("refine", "Take final numbers before preliminary ones and check the sums", refine, [BRONZE], [SILVER]),
        Step(
            "build_gold",
            "Build strategies, bets, lenders, repo and money market funds",
            build_gold,
            [SILVER],
            list(GOLD),
        ),
    ],
)
