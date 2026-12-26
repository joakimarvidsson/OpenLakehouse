"""Positions medallion pipeline: who holds US futures, from the CFTC → Bronze → Silver → Gold (ADR-0120).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_positions.reports_raw``       rows as delivered, as text, with metadata (append-only)
* ``slv_positions.positions``         one checked row for each market and report
* ``slv_positions.rejects``           rows that were set aside, with the reason
* ``gld_positions.dim_market``        every market: name, exchange, commodity, group
* ``gld_positions.fct_market_report`` positions, changes and their place in three years; joins on ``market_code``

The CFTC's words are kept. *Commercial* traders use futures for their business, such as a farm that sells its corn
ahead. *Noncommercial* traders do not, such as a fund. *Small* ones hold too little to be reported by name.
"""

from __future__ import annotations

import datetime as dt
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
from pyiceberg.expressions import And, GreaterThanOrEqual, LessThanOrEqual
from pyiceberg.schema import Schema
from pyiceberg.types import BooleanType, DateType, DoubleType, LongType, NestedField, StringType, TimestamptzType

from . import source
from .rules import FACT_CONTRACT, SILVER_CONTRACT
from .transforms import DIM_SQL, FACT_SQL, SILVER_SQL

BRONZE = "brz_positions.reports_raw"
SILVER = "slv_positions.positions"
REJECTS = "slv_positions.rejects"
DIM_MARKET = "gld_positions.dim_market"
FACT = "gld_positions.fct_market_report"
SOURCE = "https://publicreporting.cftc.gov/resource/6dca-aqww"
CREDIT = "Source: US Commodity Futures Trading Commission, Commitments of Traders, futures only"
WATERMARK = "olh.watermark.bronze_ingested_at"
MAX_WEEKS = 2200  # the reports begin in 1986

Column = tuple[str, Any, str]
_META: list[Column] = [
    ("_batch_id", StringType(), "Pipeline run that loaded it"),
    ("_ingested_at", TimestamptzType(), "When it was loaded (UTC)"),
]
_POSITIONS: list[Column] = [
    ("open_interest", LongType(), "Contracts that are open"),
    ("noncommercial_long", LongType(), "Contracts bought by large traders without a business in the goods, as funds"),
    ("noncommercial_short", LongType(), "Contracts sold by them"),
    ("noncommercial_spread", LongType(), "Contracts that they both bought and sold, for different months"),
    ("commercial_long", LongType(), "Contracts bought by large traders who use them for their business"),
    ("commercial_short", LongType(), "Contracts sold by them"),
    ("small_long", LongType(), "Contracts bought by traders too small to be reported"),
    ("small_short", LongType(), "Contracts sold by them"),
]


def _schema(columns: list[Column], key: int = 0) -> Schema:
    """The first ``key`` columns are required and identify a row."""
    return Schema(
        *[NestedField(i, name, kind, required=i <= key, doc=doc) for i, (name, kind, doc) in enumerate(columns, 1)],
        identifier_field_ids=list(range(1, key + 1)),
    )


BRONZE_SCHEMA = _schema(
    [(ours, StringType(), f"As delivered: {theirs}") for ours, theirs in source.COLUMNS.items()]
    + [("_source", StringType(), CREDIT), *_META]
)
SILVER_SCHEMA = _schema(
    [
        ("market_code", StringType(), "The CFTC's code of the market"),
        ("report_date", DateType(), "Day of the positions, mostly a Tuesday"),
        ("market_and_exchange", StringType(), "Name of the market and its exchange"),
        ("commodity", StringType(), "What is traded"),
        ("subgroup", StringType(), "The CFTC's subgroup, such as GRAINS"),
        ("group_name", StringType(), "The CFTC's group, such as AGRICULTURE"),
        ("contract_units", StringType(), "Size of one contract"),
        *_POSITIONS,
        ("traders", LongType(), "Number of large traders"),
        *_META,
    ],
    key=2,
)
REJECTS_SCHEMA = _schema(
    [
        ("market_code", StringType(), "Which market"),
        ("report_date", StringType(), "Day as delivered"),
        ("market_and_exchange", StringType(), "Name as delivered"),
        ("reason", StringType(), "Why it was set aside"),
        *_META,
    ]
)
DIM_SCHEMA = _schema(
    [
        ("market_code", StringType(), "The CFTC's code. The key that fct_market_report joins to"),
        ("market_name", StringType(), "Newest name of the market"),
        ("exchange", StringType(), "Exchange where it is traded"),
        ("commodity", StringType(), "What is traded, such as GOLD"),
        ("commodity_group", StringType(), "AGRICULTURE, NATURAL RESOURCES, FINANCIAL INSTRUMENTS or NOT CLASSIFIED"),
        ("commodity_subgroup", StringType(), "A finer group, such as GRAINS or PRECIOUS METALS"),
        ("contract_units", StringType(), "Size of one contract, such as (CONTRACTS OF 5,000 BUSHELS)"),
        ("is_consolidated", BooleanType(), "Adds up other markets of this table. Leave it out of a sum of all markets"),
        ("first_report", DateType(), "First loaded report"),
        ("last_report", DateType(), "Last loaded report"),
        ("reports", LongType(), "Number of loaded reports"),
        ("in_newest_report", BooleanType(), "Whether the newest report has it. Markets with few traders are left out"),
    ],
    key=1,
)
FACT_SCHEMA = _schema(
    [
        ("market_code", StringType(), "Which market: joins to dim_market"),
        ("report_date", DateType(), "Day of the positions, mostly a Tuesday. The report comes out some days later"),
        _POSITIONS[0],
        ("traders", LongType(), "Number of large traders"),
        *_POSITIONS[1:],
        ("noncommercial_net", LongType(), "noncommercial_long - noncommercial_short. Above 0: they bet on a rise"),
        ("commercial_net", LongType(), "commercial_long - commercial_short"),
        ("small_net", LongType(), "small_long - small_short"),
        ("noncommercial_net_share", DoubleType(), "noncommercial_net / open_interest, 0.1 = 10%"),
        ("open_interest_change", LongType(), "Change since the report before, if that is at most 14 days older"),
        ("noncommercial_net_change", LongType(), "Change since the report before, if that is at most 14 days older"),
        (
            "range_3y",
            DoubleType(),
            "Where noncommercial_net_share stands between its lowest (0) and highest (1) of the 3 years up to this "
            "report. Empty under 50 loaded reports",
        ),
    ],
    key=2,
)


def _t(ident: str) -> str:
    return f"lakehouse.{ident}"


def period(p: dict[str, Any], today: dt.date | None = None) -> tuple[dt.date, dt.date]:
    end = dt.date.fromisoformat(p["end_date"]) if p.get("end_date") else today or dt.datetime.now(dt.UTC).date()
    if not 1 <= int(p["weeks"]) <= MAX_WEEKS:
        raise ValueError(f"weeks must be from 1 to {MAX_WEEKS}")
    return end - dt.timedelta(weeks=int(p["weeks"])) + dt.timedelta(days=1), end


# ---------------------------------------------------------------------------------------------- steps
def ingest(ctx: StepContext) -> StepOutcome:
    start, end = period(ctx.params)
    ensure_namespace(ctx.catalog, "brz_positions", {"comment": f"Bronze: reports as delivered. {CREDIT}"})
    tbl = ensure_table(ctx.catalog, BRONZE, BRONZE_SCHEMA, properties={"comment": f"As delivered. {CREDIT}"})
    ctx.log(f"Asking the CFTC for {start} to {end}")
    rows = [r for page in source.fetch(get_settings().cftc_url, start, end) for r in page]
    if not ctx.quality(BRONZE, "the source has reports for this period", bool(rows), len(rows), "> 0"):
        raise DataQualityError(f"The CFTC has no reports from {start} to {end}")
    data = pa.Table.from_pylist(rows, schema=pa.schema([(c, pa.string()) for c in source.COLUMNS]))
    now = dt.datetime.now(dt.UTC)
    data = (
        data.append_column("_source", pa.array([SOURCE] * len(rows)))
        .append_column("_batch_id", pa.array([ctx.run_id] * len(rows)))
        .append_column("_ingested_at", pa.array([now] * len(rows), pa.timestamp("us", tz="UTC")))
    )
    tbl.append(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SOURCE], [BRONZE])
    n = len({r["report_date"] for r in rows})
    return StepOutcome(rows_in=len(rows), rows_out=len(rows), message=f"{n} reports, {len(rows)} rows")


def refine(ctx: StepContext) -> StepOutcome:
    """Check the new rows of Bronze and put them into Silver, in place of rows for the same market and report."""
    ensure_namespace(ctx.catalog, "slv_positions", {"comment": f"Silver: checked positions. {CREDIT}"})
    tbl = ensure_table(ctx.catalog, SILVER, SILVER_SCHEMA, properties={"comment": f"Checked positions. {CREDIT}"})
    rejects = ensure_table(ctx.catalog, REJECTS, REJECTS_SCHEMA, properties={"comment": "Rows that were set aside"})
    wm = tbl.properties.get(WATERMARK)
    batch = ctx.sql(f"SELECT * FROM {_t(BRONZE)}" + (f" WHERE _ingested_at > TIMESTAMPTZ '{wm}'" if wm else ""))
    ctx.log(f"{batch.num_rows} new rows in Bronze (watermark={wm})")
    if batch.num_rows == 0:
        return StepOutcome(rows_in=0, rows_out=0, message="no new bronze rows")
    con = duckdb.connect()
    con.register("batch", batch)
    con.execute(f"CREATE TABLE sorted AS {SILVER_SQL}")
    good = con.sql("SELECT * EXCLUDE (reason, raw_date) FROM sorted WHERE reason IS NULL").to_arrow_table()
    bad = con.sql(
        "SELECT market_code, raw_date AS report_date, market_and_exchange, reason, _batch_id, _ingested_at "
        "FROM sorted WHERE reason IS NOT NULL"
    ).to_arrow_table()
    rate = bad.num_rows / (good.num_rows + bad.num_rows)
    if not ctx.quality(SILVER, "less than 5% of the rows set aside", rate < 0.05, f"{rate:.3%}", "< 5%"):
        raise DataQualityError(f"{bad.num_rows} of {batch.num_rows} rows broke a rule, so the source may have changed")
    if bad.num_rows:
        rejects.append(conform(bad, rejects), snapshot_properties={"olh.run_id": ctx.run_id})
        ctx.log(f"Set {bad.num_rows} rows aside in {REJECTS}", "WARN")
    validate(ctx, SILVER, SILVER_CONTRACT, good)
    first, last = (f(good["report_date"]).as_py() for f in (pc.min, pc.max))
    con.register("good", good)
    con.register(
        "before", ctx.sql(f"SELECT * FROM {_t(SILVER)} WHERE report_date BETWEEN DATE '{first}' AND DATE '{last}'")
    )
    kept = con.sql("SELECT * FROM before ANTI JOIN good USING (market_code, report_date)").to_arrow_table()
    tbl.overwrite(
        pa.concat_tables([conform(good, tbl), conform(kept, tbl)]).sort_by(
            [("market_code", "ascending"), ("report_date", "ascending")]
        ),
        overwrite_filter=And(
            GreaterThanOrEqual("report_date", first.isoformat()), LessThanOrEqual("report_date", last.isoformat())
        ),
        snapshot_properties={"olh.run_id": ctx.run_id},
    )
    # Last: a run that fails before this reads the same Bronze rows again.
    set_properties(ctx.catalog.load_table(SILVER), **{WATERMARK: pc.max(batch["_ingested_at"]).as_py().isoformat()})
    ctx.lineage([BRONZE], [SILVER, REJECTS])
    return StepOutcome(
        rows_in=batch.num_rows, rows_out=good.num_rows, message=f"{good.num_rows} rows, {bad.num_rows} set aside"
    )


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_positions", {"comment": f"Gold: positions in US futures markets. {CREDIT}"})
    dim = ensure_table(ctx.catalog, DIM_MARKET, DIM_SCHEMA, properties={"comment": f"US futures markets. {CREDIT}"})
    fact = ensure_table(
        ctx.catalog,
        FACT,
        FACT_SCHEMA,
        properties={
            "comment": "Who holds futures, by market and report. Join dim_market on market_code. Net positions, "
            f"changes and range_3y are calculated. {CREDIT}"
        },
    )
    con = duckdb.connect()
    con.register("positions", ctx.sql(f"SELECT * FROM {_t(SILVER)}"))
    con.execute(f"CREATE TABLE facts AS {FACT_SQL}")
    con.execute(f"CREATE TABLE dim AS {DIM_SQL}")
    facts = con.sql("SELECT * FROM facts ORDER BY market_code, report_date").to_arrow_table()
    n = con.execute("SELECT count(*) FROM positions").fetchall()[0][0]
    lost = con.execute("SELECT count(*) FROM facts ANTI JOIN dim USING (market_code)").fetchall()[0][0]
    checks = [
        ctx.quality(FACT, "one row for each checked position", facts.num_rows == n > 0, facts.num_rows, n),
        ctx.quality(FACT, "every market is in dim_market", lost == 0, lost, 0),
    ]
    if not all(checks):
        raise DataQualityError("the facts and the markets do not fit together")
    validate(ctx, FACT, FACT_CONTRACT, facts)
    markets = con.sql("SELECT * FROM dim ORDER BY market_code").to_arrow_table()
    # Only after every check: a run that fails leaves Gold as it was. The dimension goes first, so that no fact is
    # without its market in between.
    dim.overwrite(conform(markets, dim), snapshot_properties={"olh.run_id": ctx.run_id})
    fact.overwrite(conform(facts, fact), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SILVER], [DIM_MARKET, FACT])
    return StepOutcome(
        rows_in=n,
        rows_out=facts.num_rows,
        snapshot_id=ctx.catalog.load_table(FACT).current_snapshot().snapshot_id,
        message=f"{markets.num_rows} markets",
    )


pipeline = Pipeline(
    name="positions_medallion",
    title="Futures positions: Bronze → Silver → Gold",
    description="Loads the weekly report of the CFTC on who holds US futures, from corn and gold to interest rates and "
    "share indexes, and builds a market dimension and a fact table in Gold.",
    domain="positions",
    example="In which commodity futures do hedge funds hold the largest net long positions?",
    refresh=Refresh("0 6 * * 6", params={"weeks": 8}),
    headlines=(
        Headline(
            "Net bets of large speculators on gold",
            "gld_positions.fct_market_report",
            "noncommercial_net",
            "report_date",
            "contracts",
            "market_code = '088691'",
        ),
        Headline(
            "Net bets of large speculators on Bitcoin",
            "gld_positions.fct_market_report",
            "noncommercial_net",
            "report_date",
            "contracts",
            "market_code = '133741'",
        ),
    ),
    joins=(Join(FACT, DIM_MARKET, "market_code"),),
    topics=(
        "futures position",
        "cot report",
        "commitments of traders",
        "cftc",
        "speculator",
        "hedge fund",
        "open interest",
        "futures market",
    ),
    params=[
        Param("weeks", "integer", 156, "How many weeks of reports to load, up to the last day"),
        Param("end_date", "date", None, "Last day to load. Empty: today"),
    ],
    steps=[
        Step("ingest", "Download the reports and append them", ingest, [SOURCE], [BRONZE]),
        Step("refine", "Check each row, set bad ones aside", refine, [BRONZE], [SILVER, REJECTS]),
        Step("build_gold", "Build the market dimension and the facts", build_gold, [SILVER], [DIM_MARKET, FACT]),
    ],
    validate=lambda p: (period(p), None)[1],
)
