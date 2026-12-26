"""Commodities medallion pipeline: monthly prices of the World Bank → Bronze → Silver → Gold (ADR-0121).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_commodities.prices_raw``, ``descriptions_raw``  every edition as delivered, as text, with metadata (append-only)
* ``slv_commodities.prices``           one checked price for each commodity and month, from the newest edition
* ``slv_commodities.rejects``          cells of the newest edition that were set aside, with the reason
* ``gld_commodities.dim_commodity``    every commodity: name, group, unit, what exactly the price stands for
* ``gld_commodities.fct_commodity_month``  prices and their changes; joins to the dimension on ``commodity``

Each edition is complete since 1960 and corrects earlier months. So Silver is replaced by the newest edition, and the
earlier ones stay in Bronze. An edition that is loaded already is not stored again.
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
from pyiceberg.types import DateType, DoubleType, LongType, NestedField, StringType, TimestamptzType

from . import source
from .rules import FACT_CONTRACT, SILVER_CONTRACT
from .series import SERIES, known
from .transforms import DIM_SQL, FACT_SQL, SILVER_SQL

PRICES_RAW = "brz_commodities.prices_raw"
DESCRIPTIONS_RAW = "brz_commodities.descriptions_raw"
SILVER = "slv_commodities.prices"
REJECTS = "slv_commodities.rejects"
DIM_COMMODITY = "gld_commodities.dim_commodity"
FACT = "gld_commodities.fct_commodity_month"
SOURCE = "https://www.worldbank.org/en/research/commodity-markets"
CREDIT = "Source: World Bank, Commodity Price Data (The Pink Sheet), CC BY 4.0"
DELIVERED = ("series", "unit", "month", "price")

Column = tuple[str, Any, str]
_META: list[Column] = [
    ("_batch_id", StringType(), "Pipeline run that loaded it"),
    ("_ingested_at", TimestamptzType(), "When it was loaded (UTC)"),
]
_COMMODITY: Column = ("commodity", StringType(), "Short name, such as crude_oil_wti")
_MONTH: Column = ("month", DateType(), "First day of the month")
_PRICE: Column = (
    "price",
    DoubleType(),
    "Average of the month in the money of that time. The unit is in dim_commodity",
)


def _schema(columns: list[Column], key: int = 0) -> Schema:
    """The first ``key`` columns are required and identify a row."""
    return Schema(
        *[NestedField(i, name, kind, required=i <= key, doc=doc) for i, (name, kind, doc) in enumerate(columns, 1)],
        identifier_field_ids=list(range(1, key + 1)),
    )


def _raw(*names: str) -> Schema:
    return _schema(
        [(c, StringType(), "As delivered") for c in names]
        + [
            ("edition", StringType(), "Date of the edition as the World Bank writes it"),
            ("_source", StringType(), "Address of the workbook"),
            *_META,
        ]
    )


SILVER_SCHEMA = _schema([_COMMODITY, _MONTH, _PRICE, *_META], key=2)
REJECTS_SCHEMA = _schema(
    [
        ("series", StringType(), "Name at the World Bank"),
        ("month", StringType(), "Month as delivered"),
        ("price", StringType(), "Price as delivered"),
        ("reason", StringType(), "Why it was set aside"),
        *_META,
    ]
)
DIM_SCHEMA = _schema(
    [
        ("commodity", StringType(), "Short name. The key that fct_commodity_month joins to"),
        ("commodity_name", StringType(), "Name at the World Bank"),
        ("commodity_group", StringType(), "Such as Energy, Grains or Precious metals"),
        ("unit", StringType(), "Unit of the price, such as $/bbl. $/mt is US dollars for 1,000 kg"),
        ("description", StringType(), "Quality, place and source of the price, and when they changed"),
        (
            "futures_market_code",
            StringType(),
            "Futures market of the same goods: joins to gld_positions.dim_market on market_code. Empty: none",
        ),
        ("first_month", DateType(), "First month with a price"),
        ("last_month", DateType(), "Last month with a price"),
        ("months", LongType(), "Number of months with a price"),
    ],
    key=1,
)
FACT_SCHEMA = _schema(
    [
        ("commodity", StringType(), "Which commodity: joins to dim_commodity"),
        _MONTH,
        _PRICE,
        ("change_1m", DoubleType(), "Change to the month before, 0.01 = 1%"),
        ("change_12m", DoubleType(), "Change to the same month a year before, 0.01 = 1%"),
        ("index_2010", DoubleType(), "Price as a share of the average of 2010, which is 100. Compares goods"),
    ],
    key=2,
)


def _t(ident: str) -> str:
    return f"lakehouse.{ident}"


def _newest(ident: str) -> str:
    return f"SELECT * FROM {_t(ident)} WHERE _ingested_at = (SELECT max(_ingested_at) FROM {_t(ident)})"


# ---------------------------------------------------------------------------------------------- steps
def ingest(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "brz_commodities", {"comment": f"Bronze: prices as delivered. {CREDIT}"})
    comment = {"comment": f"Every edition as delivered. {CREDIT}"}
    prices = ensure_table(ctx.catalog, PRICES_RAW, _raw(*DELIVERED), properties=comment)
    descriptions = ensure_table(ctx.catalog, DESCRIPTIONS_RAW, _raw("description"), properties=comment)
    found = source.fetch(get_settings().commodities_url)
    ctx.log(f"Edition of {found.updated}: {found.url}")
    n = len(found.prices)
    if not ctx.quality(PRICES_RAW, "the workbook has prices", n > 0, n, "> 0"):
        raise DataQualityError("The World Bank's workbook has no prices")
    # Not only the date is compared: a correction can come under the same one.
    data = pa.Table.from_pylist(found.prices, schema=pa.schema([(c, pa.string()) for c in DELIVERED]))
    order = "ORDER BY ALL"
    before = ctx.sql(f"SELECT {', '.join(DELIVERED)} FROM ({_newest(PRICES_RAW)}) {order}")
    if (
        before.num_rows == n
        and before.to_pylist() == duckdb.sql(f"SELECT * FROM data {order}").to_arrow_table().to_pylist()
    ):
        return StepOutcome(rows_in=n, rows_out=0, message=f"the edition of {found.updated} is loaded already")
    now = dt.datetime.now(dt.UTC)

    def append(tbl: Any, rows: pa.Table) -> None:
        for name, value in (("edition", found.updated), ("_source", found.url), ("_batch_id", ctx.run_id)):
            rows = rows.append_column(name, pa.array([value] * rows.num_rows, pa.string()))
        rows = rows.append_column("_ingested_at", pa.array([now] * rows.num_rows, pa.timestamp("us", tz="UTC")))
        tbl.append(conform(rows, tbl), snapshot_properties={"olh.run_id": ctx.run_id})

    # The prices last: they decide which edition is the newest.
    append(descriptions, pa.table({"description": pa.array(found.descriptions, pa.string())}))
    append(prices, data)
    ctx.lineage([SOURCE], [PRICES_RAW, DESCRIPTIONS_RAW])
    return StepOutcome(rows_in=n, rows_out=n, message=f"edition of {found.updated}, {n} cells")


def _series(ctx: StepContext) -> pa.Table:
    """The commodities of the newest edition, with what the World Bank says about each."""
    delivered = ctx.sql(f"SELECT series, any_value(unit) AS unit FROM ({_newest(PRICES_RAW)}) GROUP BY series")
    texts = [r["description"] for r in ctx.sql(_newest(DESCRIPTIONS_RAW)).to_pylist()]
    rows = []
    for r in delivered.to_pylist():
        s = known(r["series"])
        rows.append(
            {
                "commodity": s.key,
                "series": r["series"],
                "commodity_group": s.group,
                "unit": (r["unit"] or "").strip("() ") or None,
                "description": next((t for t in texts if s.described and t.startswith(s.described)), None),
                "futures_market_code": s.futures,
            }
        )
    names = ("commodity", "series", "commodity_group", "unit", "description", "futures_market_code")
    return pa.Table.from_pylist(rows, schema=pa.schema([(c, pa.string()) for c in names]))


def refine(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "slv_commodities", {"comment": f"Silver: checked prices. {CREDIT}"})
    tbl = ensure_table(ctx.catalog, SILVER, SILVER_SCHEMA, properties={"comment": f"Checked prices. {CREDIT}"})
    rejects = ensure_table(
        ctx.catalog, REJECTS, REJECTS_SCHEMA, properties={"comment": "Cells of the newest edition that were set aside"}
    )
    con = duckdb.connect()
    con.register("batch", ctx.sql(_newest(PRICES_RAW)))
    series = _series(ctx)
    con.register("series", series)
    con.execute(f"CREATE TABLE sorted AS {SILVER_SQL}")
    good = con.sql(
        "SELECT commodity, month, price, _batch_id, _ingested_at FROM sorted WHERE reason IS NULL ORDER BY 1, 2"
    ).to_arrow_table()
    bad = con.sql(
        "SELECT series, raw_month AS month, raw_price AS price, reason, _batch_id, _ingested_at FROM sorted "
        "WHERE reason IS NOT NULL ORDER BY 1, 2"
    ).to_arrow_table()
    n = good.num_rows + bad.num_rows
    before = ctx.sql(f"SELECT count(*) AS n FROM {_t(SILVER)}").to_pylist()[0]["n"]
    new = sorted(set(series["series"].to_pylist()) - set(SERIES))
    ctx.quality(SILVER, "every series is known", not new, ", ".join(new) or "all", "all", warn_only=True)
    checks = [
        ctx.quality(SILVER, "less than 5% of the prices set aside", bad.num_rows < 0.05 * n, bad.num_rows, f"of {n}"),
        ctx.quality(SILVER, "no prices got lost", good.num_rows >= 0.95 * before, good.num_rows, f"about {before}"),
    ]
    if not all(checks):
        raise DataQualityError(f"{bad.num_rows} of {n} prices broke a rule, and {before} were there before")
    if bad.num_rows:
        ctx.log(f"Set {bad.num_rows} prices aside in {REJECTS}", "WARN")
    validate(ctx, SILVER, SILVER_CONTRACT, good)
    rejects.overwrite(conform(bad, rejects), snapshot_properties={"olh.run_id": ctx.run_id})
    tbl.overwrite(conform(good, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([PRICES_RAW], [SILVER, REJECTS])
    return StepOutcome(rows_in=n, rows_out=good.num_rows, message=f"{good.num_rows} prices, {bad.num_rows} set aside")


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_commodities", {"comment": f"Gold: prices of commodities. {CREDIT}"})
    dim = ensure_table(ctx.catalog, DIM_COMMODITY, DIM_SCHEMA, properties={"comment": f"Commodities. {CREDIT}"})
    fact = ensure_table(
        ctx.catalog,
        FACT,
        FACT_SCHEMA,
        properties={
            "comment": "Prices by commodity and month. Join dim_commodity on commodity. Changes and index_2010 are "
            f"calculated. {CREDIT}"
        },
    )
    con = duckdb.connect()
    con.register("prices", ctx.sql(f"SELECT * FROM {_t(SILVER)}"))
    con.register("series", _series(ctx))
    con.execute(f"CREATE TABLE facts AS {FACT_SQL}")
    con.execute(f"CREATE TABLE dim AS {DIM_SQL}")
    facts = con.sql("SELECT * FROM facts ORDER BY commodity, month").to_arrow_table()
    n = con.execute("SELECT count(*) FROM prices").fetchall()[0][0]
    lost = con.execute("SELECT count(*) FROM facts ANTI JOIN dim USING (commodity)").fetchall()[0][0]
    checks = [
        ctx.quality(FACT, "one row for each checked price", facts.num_rows == n > 0, facts.num_rows, n),
        ctx.quality(FACT, "every commodity is in dim_commodity", lost == 0, lost, 0),
    ]
    if not all(checks):
        raise DataQualityError("the facts and the commodities do not fit together")
    validate(ctx, FACT, FACT_CONTRACT, facts)
    commodities = con.sql("SELECT * FROM dim ORDER BY commodity").to_arrow_table()
    # Only after every check: a run that fails leaves Gold as it was. The dimension goes first, so that no fact is
    # without its commodity in between.
    dim.overwrite(conform(commodities, dim), snapshot_properties={"olh.run_id": ctx.run_id})
    fact.overwrite(conform(facts, fact), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SILVER, PRICES_RAW, DESCRIPTIONS_RAW], [DIM_COMMODITY, FACT])
    return StepOutcome(
        rows_in=n,
        rows_out=facts.num_rows,
        snapshot_id=ctx.catalog.load_table(FACT).current_snapshot().snapshot_id,
        message=f"{commodities.num_rows} commodities",
    )


RAW = [PRICES_RAW, DESCRIPTIONS_RAW]
pipeline = Pipeline(
    name="commodities_medallion",
    title="Commodity prices: Bronze → Silver → Gold",
    description="Loads the World Bank's monthly prices of about 70 raw materials since 1960, from crude oil and wheat "
    "to copper and gold, and builds a commodity dimension and a monthly fact table in Gold.",
    domain="commodities",
    example="How did the gold price and the copper price change over the last year?",
    refresh=Refresh("10 7 * * 1"),
    headlines=(
        Headline(
            "Price of gold",
            "gld_commodities.fct_commodity_month",
            "price",
            "month",
            "USD per ounce",
            "commodity = 'gold'",
        ),
        Headline(
            "Price of Brent oil",
            "gld_commodities.fct_commodity_month",
            "price",
            "month",
            "USD per barrel",
            "commodity = 'crude_oil_brent'",
        ),
        Headline(
            "Price of copper",
            "gld_commodities.fct_commodity_month",
            "price",
            "month",
            "USD per tonne",
            "commodity = 'copper'",
        ),
        Headline(
            "Price of wheat",
            "gld_commodities.fct_commodity_month",
            "price",
            "month",
            "USD per tonne",
            "commodity = 'wheat_us_hrw'",
        ),
        Headline(
            "Price of coffee (arabica)",
            "gld_commodities.fct_commodity_month",
            "price",
            "month",
            "USD per kg",
            "commodity = 'coffee_arabica'",
        ),
    ),
    joins=(
        Join(FACT, DIM_COMMODITY, "commodity"),
        Join(DIM_COMMODITY, "gld_positions.dim_market", "futures_market_code", "market_code"),
    ),
    topics=(
        "commodity",
        "commodity price",
        "raw material",
        "crude oil",
        "oil price",
        "brent",
        "natural gas",
        "coal",
        "copper",
        "aluminum",
        "nickel",
        "zinc",
        "iron ore",
        "gold price",
        "price of gold",
        "silver price",
        "price of silver",
        "platinum",
        "fertilizer",
        "corn price",
        "wheat price",
        "coffee price",
        "cocoa",
        "pink sheet",
    ),
    steps=[
        Step("ingest", "Download the newest edition and append it", ingest, [SOURCE], RAW),
        Step("refine", "Check each price, set bad ones aside", refine, RAW, [SILVER, REJECTS]),
        Step(
            "build_gold",
            "Build the commodity dimension and the facts",
            build_gold,
            [SILVER, *RAW],
            [DIM_COMMODITY, FACT],
        ),
    ],
)
