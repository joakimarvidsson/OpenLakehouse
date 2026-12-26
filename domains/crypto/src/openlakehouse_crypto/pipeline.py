"""Crypto medallion pipeline: perpetual futures of the exchange Hyperliquid → Bronze → Silver → Gold (ADR-0118).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_crypto.coins_raw``, ``candles_raw``, ``funding_raw``, ``venues_raw``   as delivered, as text (append-only)
* ``slv_crypto.candles_daily``   one checked row for each coin and day
* ``slv_crypto.funding_hourly``  one checked row for each coin and hour
* ``slv_crypto.market_daily``    open interest and price of every coin when a day was loaded (ADR-0152)
* ``slv_crypto.venues_daily``    the funding rate of every coin here and at other exchanges on that day
* ``slv_crypto.rejects``         rows that were set aside, with the reason
* ``gld_crypto.dim_coin``        every coin of the exchange
* ``gld_crypto.fct_coin_day``    prices, returns, volatility and funding by day; joins to the dimension on ``coin``
* ``gld_crypto.fct_coin_snapshot``    open interest of every coin by day; joins on ``coin``
* ``gld_crypto.fct_venue_funding``    funding rates of a coin at several exchanges by day; joins on ``coin``

It only reads public market data. There is no code here that knows a wallet or places an order (ADR-0023).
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
from pyiceberg.types import (
    BooleanType,
    DateType,
    DoubleType,
    IntegerType,
    LongType,
    NestedField,
    StringType,
    TimestampType,
    TimestamptzType,
)

from .rules import CANDLES_CONTRACT, FACT_CONTRACT, FUNDING_CONTRACT, MARKET_CONTRACT, VENUE_CONTRACT
from .source import DAY_MS, Exchange, Row, day_ms
from .transforms import (
    CANDLES_SQL,
    DIM_SQL,
    FACT_SQL,
    FUNDING_SQL,
    MARKET_SQL,
    NO_TRADES,
    SNAPSHOT_SQL,
    VENUE_FACT_SQL,
    VENUE_SQL,
)

COINS_RAW = "brz_crypto.coins_raw"
CANDLES_RAW = "brz_crypto.candles_raw"
FUNDING_RAW = "brz_crypto.funding_raw"
VENUES_RAW = "brz_crypto.venues_raw"
CANDLES = "slv_crypto.candles_daily"
FUNDING = "slv_crypto.funding_hourly"
MARKET = "slv_crypto.market_daily"
VENUES = "slv_crypto.venues_daily"
REJECTS = "slv_crypto.rejects"
DIM_COIN = "gld_crypto.dim_coin"
FACT = "gld_crypto.fct_coin_day"
SNAPSHOT = "gld_crypto.fct_coin_snapshot"
VENUE_FACT = "gld_crypto.fct_venue_funding"
SOURCE = "https://api.hyperliquid.xyz/info"
CREDIT = "Source: Hyperliquid, public market data"
WATERMARK = "olh.watermark.bronze_ingested_at"
MAX_COINS, MAX_DAYS = 100, 2000
HOUR_MS = 3_600_000

Column = tuple[str, Any, str]
_META: list[Column] = [
    ("_batch_id", StringType(), "Pipeline run that loaded it"),
    ("_ingested_at", TimestamptzType(), "When it was loaded (UTC)"),
]
_COIN: Column = ("coin", StringType(), "Name of the coin at the exchange")
_PRICES: list[Column] = [
    ("open", DoubleType(), "First price of the day, USD"),
    ("high", DoubleType(), "Highest price of the day, USD"),
    ("low", DoubleType(), "Lowest price of the day, USD"),
    ("close", DoubleType(), "Last price of the day, USD"),
    ("volume", DoubleType(), "Traded amount, in units of the coin"),
]


def _schema(columns: list[Column], key: int = 0) -> Schema:
    """The first ``key`` columns are required and identify a row."""
    return Schema(
        *[NestedField(i, name, kind, required=i <= key, doc=doc) for i, (name, kind, doc) in enumerate(columns, 1)],
        identifier_field_ids=list(range(1, key + 1)),
    )


def _raw(*names: str) -> Schema:
    return _schema([(c, StringType(), "As delivered") for c in names] + [("_source", StringType(), CREDIT), *_META])


_NOW = ("open_interest", "mark_price", "oracle_price", "funding_rate")
RAW = {
    COINS_RAW: _raw("coin", "size_decimals", "max_leverage", "delisted", "volume_usd_24h", *_NOW),
    CANDLES_RAW: _raw("coin", "opened_ms", "open", "high", "low", "close", "volume", "trades"),
    FUNDING_RAW: _raw("coin", "time_ms", "funding_rate", "premium"),
    VENUES_RAW: _raw("coin", "venue", "funding_rate", "interval_hours"),
}
CANDLES_SCHEMA = _schema(
    [
        _COIN,
        ("trade_date", DateType(), "Day in UTC"),
        *_PRICES,
        ("trades", LongType(), "Number of trades"),
        *_META,
    ],
    key=2,
)
FUNDING_SCHEMA = _schema(
    [
        _COIN,
        ("hour", TimestampType(), "Hour in UTC at which the rate was paid"),
        ("funding_rate", DoubleType(), "Rate of the hour. Positive: who bet on a rise paid who bet on a fall"),
        ("premium", DoubleType(), "How far the future was above the price elsewhere, 0.01 = 1%"),
        *_META,
    ],
    key=2,
)
_SNAPSHOT_DATE: Column = ("snapshot_date", DateType(), "Day in UTC on which it was loaded")
_VENUE: list[Column] = [
    ("venue", StringType(), "Exchange: Hyperliquid, Binance or Bybit"),
    _SNAPSHOT_DATE,
    ("funding_rate", DoubleType(), "Next rate, for one payment. Do not compare exchanges with it"),
    ("interval_hours", IntegerType(), "Hours between two payments. Empty: not delivered"),
]
MARKET_SCHEMA = _schema(
    [
        _COIN,
        _SNAPSHOT_DATE,
        ("snapshot_at", TimestamptzType(), "When it was loaded (UTC)"),
        ("mark_price", DoubleType(), "Price that the exchange counts with, USD"),
        ("oracle_price", DoubleType(), "Price at other exchanges, USD"),
        ("open_interest", DoubleType(), "Open futures, in units of the coin"),
        ("volume_usd_24h", DoubleType(), "Traded in the 24 hours before, USD"),
        ("funding_rate", DoubleType(), "Rate of the hour"),
        *_META,
    ],
    key=2,
)
VENUES_SCHEMA = _schema([_COIN, *_VENUE, *_META], key=3)
REJECTS_SCHEMA = _schema(
    [
        ("table_name", StringType(), "Which table the row was meant for"),
        ("coin", StringType(), "Which coin"),
        ("time_ms", StringType(), "Time as delivered, milliseconds since 1970"),
        ("reason", StringType(), "Why it was set aside"),
        *_META,
    ]
)
DIM_SCHEMA = _schema(
    [
        ("coin", StringType(), "Name of the coin at the exchange. The key that fct_coin_day joins to"),
        ("units", IntegerType(), "How many coins one unit is: kPEPE is 1,000 PEPE"),
        ("is_listed", BooleanType(), "Whether it can still be traded"),
        ("max_leverage", IntegerType(), "Highest leverage that the exchange allows"),
        ("size_decimals", IntegerType(), "Decimals of an order's size"),
        ("first_date", DateType(), "First loaded day"),
        ("last_date", DateType(), "Last loaded day"),
        ("trading_days", LongType(), "Number of loaded days. 0: only its description was loaded"),
        ("typical_volume_usd", DoubleType(), "Median of the daily volume, about, USD"),
    ],
    key=1,
)
FACT_SCHEMA = _schema(
    [
        ("coin", StringType(), "Which coin: joins to dim_coin"),
        ("trade_date", DateType(), "Day in UTC"),
        *_PRICES,
        ("volume_usd", DoubleType(), "volume * close, about the traded amount in USD"),
        ("trades", LongType(), "Number of trades"),
        ("return_1d", DoubleType(), "Change of the close to the day before, 0.01 = 1%"),
        ("volatility_30d", DoubleType(), "How much the returns of 30 days vary, for a year. Empty under 20 days"),
        ("funding_rate", DoubleType(), "Sum of the hourly funding rates of the day"),
        ("funding_hours", LongType(), "Number of hours with a funding rate"),
        ("funding_rate_yearly", DoubleType(), "Average hourly rate of the day times the hours of a year"),
    ],
    key=2,
)
SNAPSHOT_SCHEMA = _schema(
    [
        ("coin", StringType(), "Which coin: joins to dim_coin"),
        _SNAPSHOT_DATE,
        ("snapshot_at", TimestamptzType(), "When it was loaded (UTC)"),
        ("mark_price", DoubleType(), "Price at that time, USD"),
        ("oracle_price", DoubleType(), "Price at other exchanges at that time, USD"),
        ("open_interest", DoubleType(), "Open futures at that time, in units of the coin. Never add days"),
        ("open_interest_usd", DoubleType(), "Open interest in USD. Add coins of one day, never days"),
        ("open_interest_change_1d", DoubleType(), "Change of open_interest to the day before, 0.01 = 1%"),
        ("volume_usd_24h", DoubleType(), "Traded in the 24 hours before, USD"),
        ("funding_rate_yearly", DoubleType(), "Rate of that hour times the hours of a year. 0.1 = 10%"),
    ],
    key=2,
)
VENUE_FACT_SCHEMA = _schema(
    [
        ("coin", StringType(), "Which coin: joins to dim_coin"),
        *_VENUE,
        ("funding_rate_yearly", DoubleType(), "Next rate for a whole year, 0.1 = 10%. Compare exchanges with it"),
    ],
    key=3,
)


def _t(ident: str) -> str:
    return f"lakehouse.{ident}"


def named(p: dict[str, Any]) -> list[str]:
    return [c for c in str(p.get("coins") or "").replace(" ", "").split(",") if c]


def period(p: dict[str, Any], today: dt.date | None = None) -> tuple[dt.date, dt.date]:
    """Whole days only, so the newest is yesterday."""
    yesterday = (today or dt.datetime.now(dt.UTC).date()) - dt.timedelta(days=1)
    end = dt.date.fromisoformat(p["end_date"]) if p.get("end_date") else yesterday
    if not 1 <= int(p["days"]) <= MAX_DAYS:
        raise ValueError(f"days must be from 1 to {MAX_DAYS}")
    if end > yesterday:
        raise ValueError(f"end_date must be a day that is over: {yesterday} or before")
    return end - dt.timedelta(days=int(p["days"]) - 1), end


def _check(p: dict[str, Any]) -> None:
    period(p)
    if not 1 <= int(p["top"]) <= MAX_COINS or len(named(p)) > MAX_COINS:
        raise ValueError(f"top must be from 1 to {MAX_COINS}, and coins can name at most {MAX_COINS}")


def choose(p: dict[str, Any], universe: list[Row]) -> list[str]:
    """The coins that were named, or the most traded of the last 24 hours."""
    known = {str(c["coin"]): c for c in universe}
    if names := named(p):
        if unknown := [c for c in names if c not in known]:
            raise ValueError(f"Hyperliquid has no coin {', '.join(unknown)}. Names are case-sensitive, such as BTC")
        return list(dict.fromkeys(names))
    listed = [c for c, d in known.items() if d["delisted"] != "true"]
    return sorted(listed, key=lambda c: (-float(known[c]["volume_usd_24h"] or 0), c))[: int(p["top"])]


def _append(ctx: StepContext, ident: str, rows: list[Row]) -> None:
    schema = RAW[ident]
    tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": f"As delivered. {CREDIT}"})
    if not rows:
        return
    now = dt.datetime.now(dt.UTC)
    names = [f.name for f in schema.fields if not f.name.startswith("_")]
    data = pa.Table.from_pylist(rows, schema=pa.schema([(c, pa.string()) for c in names]))
    data = (
        data.append_column("_source", pa.array([SOURCE] * len(rows)))
        .append_column("_batch_id", pa.array([ctx.run_id] * len(rows)))
        .append_column("_ingested_at", pa.array([now] * len(rows), pa.timestamp("us", tz="UTC")))
    )
    tbl.append(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})


def _funding_from(ctx: StepContext, start: dt.date, end: dt.date) -> dict[str, int]:
    """Funding rates never change, so a coin whose first hours are known is asked for the later ones only."""
    if not ctx.catalog.table_exists(FUNDING):
        return {}
    known = ctx.sql(
        f"SELECT coin, epoch_ms(max(hour)) AS newest FROM {_t(FUNDING)} "
        f"WHERE hour >= DATE '{start}' AND hour < DATE '{end}' + 1 GROUP BY coin "
        # Some hours can be missing at the exchange itself. More than that is a gap to fill.
        f"HAVING count(*) >= 0.98 * (date_diff('hour', TIMESTAMP '{start}', max(hour)) + 1)"
    )
    return {r["coin"]: r["newest"] + HOUR_MS for r in known.to_pylist()}


# ---------------------------------------------------------------------------------------------- steps
def ingest(ctx: StepContext) -> StepOutcome:
    start, end = period(ctx.params)
    ensure_namespace(ctx.catalog, "brz_crypto", {"comment": f"Bronze: market data as delivered. {CREDIT}"})
    later = _funding_from(ctx, start, end)
    candles: list[Row] = []
    funding: list[Row] = []
    with Exchange(get_settings().hyperliquid_url) as exchange:
        universe, venues = exchange.coins(), exchange.venues()
        coins = choose(ctx.params, universe)
        ctx.log(f"Asking Hyperliquid for {', '.join(coins)}, {start} to {end}")
        for n, coin in enumerate(coins, 1):
            candles += exchange.candles(coin, start, end)
            funding += exchange.funding(coin, later.get(coin, day_ms(start)), day_ms(end) + DAY_MS - 1)
            ctx.log(f"{coin} loaded ({n} of {len(coins)})")
    if not ctx.quality(CANDLES_RAW, "the source has prices for this period", bool(candles), len(candles), "> 0"):
        raise DataQualityError(f"Hyperliquid has no prices from {start} to {end}")
    silent = sorted(set(coins) - {str(r["coin"]) for r in candles})
    ctx.quality(CANDLES_RAW, "every coin has prices", not silent, ", ".join(silent) or "all", "all", warn_only=True)
    for ident, rows in (
        (COINS_RAW, universe),
        (VENUES_RAW, venues),
        (CANDLES_RAW, candles),
        (FUNDING_RAW, funding),
    ):
        _append(ctx, ident, rows)
    ctx.lineage([SOURCE], list(RAW))
    n = len(universe) + len(venues) + len(candles) + len(funding)
    return StepOutcome(rows_in=n, rows_out=n, message=f"{len(candles)} days and {len(funding)} hours of coins")


def _refine(ctx: StepContext, raw: str, silver: str, schema: Schema, sql: str, contract: Any) -> StepOutcome:
    """Check the new rows of one Bronze table and put them into Silver, in place of rows with the same key. The last
    column of the key is the time."""
    key = [schema.find_field(i).name for i in schema.identifier_field_ids]
    time = key[-1]
    ensure_namespace(ctx.catalog, "slv_crypto", {"comment": f"Silver: checked market data. {CREDIT}"})
    tbl = ensure_table(ctx.catalog, silver, schema, properties={"comment": f"Checked rows by coin. {CREDIT}"})
    rejects = ensure_table(ctx.catalog, REJECTS, REJECTS_SCHEMA, properties={"comment": "Rows that were set aside"})
    wm = tbl.properties.get(WATERMARK)
    batch = ctx.sql(f"SELECT * FROM {_t(raw)}" + (f" WHERE _ingested_at > TIMESTAMPTZ '{wm}'" if wm else ""))
    ctx.log(f"{batch.num_rows} new rows in Bronze (watermark={wm})")
    if batch.num_rows == 0:
        return StepOutcome(rows_in=0, rows_out=0, message="no new bronze rows")
    con = duckdb.connect()
    con.register("batch", batch)
    con.execute(f"CREATE TABLE sorted AS {sql}")
    raw_time = "opened_ms" if silver == CANDLES else "time_ms"
    good = con.sql(f"SELECT * EXCLUDE (reason, {raw_time}) FROM sorted WHERE reason IS NULL").to_arrow_table()
    bad = con.sql(
        f"SELECT '{silver}' AS table_name, coin, {raw_time} AS time_ms, reason, _batch_id, _ingested_at "
        "FROM sorted WHERE reason IS NOT NULL"
    ).to_arrow_table()
    # Days without a trade are normal for a small coin, so they do not say that the source changed.
    broken = sum(r != NO_TRADES for r in bad["reason"].to_pylist())
    rate = broken / max(good.num_rows + bad.num_rows, 1)
    if not ctx.quality(silver, "less than 5% of the rows set aside", rate < 0.05, f"{rate:.3%}", "< 5%"):
        raise DataQualityError(f"{broken} of {batch.num_rows} rows broke a rule, so the source may have changed")
    if bad.num_rows:
        rejects.append(conform(bad, rejects), snapshot_properties={"olh.run_id": ctx.run_id})
        ctx.log(f"Set {bad.num_rows} rows aside in {REJECTS}", "WARN")
    if good.num_rows:
        validate(ctx, silver, contract, good)
        first, last = (f(good[time]).as_py() for f in (pc.min, pc.max))
        con.register("good", good)
        con.register(
            "before",
            ctx.sql(f"SELECT * FROM {_t(silver)} WHERE {time} BETWEEN TIMESTAMP '{first}' AND TIMESTAMP '{last}'"),
        )
        kept = con.sql(f"SELECT * FROM before ANTI JOIN good USING ({', '.join(key)})").to_arrow_table()
        tbl.overwrite(
            pa.concat_tables([conform(good, tbl), conform(kept, tbl)]).sort_by([(c, "ascending") for c in key]),
            overwrite_filter=And(GreaterThanOrEqual(time, first.isoformat()), LessThanOrEqual(time, last.isoformat())),
            snapshot_properties={"olh.run_id": ctx.run_id},
        )
    # Last: a run that fails before this reads the same Bronze rows again.
    set_properties(ctx.catalog.load_table(silver), **{WATERMARK: pc.max(batch["_ingested_at"]).as_py().isoformat()})
    ctx.lineage([raw], [silver, REJECTS])
    return StepOutcome(
        rows_in=batch.num_rows, rows_out=good.num_rows, message=f"{good.num_rows} rows, {bad.num_rows} set aside"
    )


def refine_candles(ctx: StepContext) -> StepOutcome:
    return _refine(ctx, CANDLES_RAW, CANDLES, CANDLES_SCHEMA, CANDLES_SQL, CANDLES_CONTRACT)


def refine_funding(ctx: StepContext) -> StepOutcome:
    return _refine(ctx, FUNDING_RAW, FUNDING, FUNDING_SCHEMA, FUNDING_SQL, FUNDING_CONTRACT)


def refine_market(ctx: StepContext) -> StepOutcome:
    market = _refine(ctx, COINS_RAW, MARKET, MARKET_SCHEMA, MARKET_SQL, MARKET_CONTRACT)
    venues = _refine(ctx, VENUES_RAW, VENUES, VENUES_SCHEMA, VENUE_SQL, VENUE_CONTRACT)
    return StepOutcome(
        rows_in=market.rows_in + venues.rows_in,
        rows_out=market.rows_out + venues.rows_out,
        message=f"coins: {market.message}; exchanges: {venues.message}",
    )


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_crypto", {"comment": f"Gold: crypto prices and funding by day. {CREDIT}"})
    dim = ensure_table(
        ctx.catalog, DIM_COIN, DIM_SCHEMA, properties={"comment": f"Coins with a perpetual future. {CREDIT}"}
    )
    fact = ensure_table(
        ctx.catalog,
        FACT,
        FACT_SCHEMA,
        properties={
            "comment": "Perpetual futures by coin and day. Join dim_coin on coin. Returns, volatility and yearly "
            f"funding are calculated. {CREDIT}"
        },
    )
    snapshot = ensure_table(
        ctx.catalog,
        SNAPSHOT,
        SNAPSHOT_SCHEMA,
        properties={
            "comment": "Open interest, price and volume of every coin, once for each day since the first load. Join "
            f"dim_coin on coin. {CREDIT}"
        },
    )
    venue = ensure_table(
        ctx.catalog,
        VENUE_FACT,
        VENUE_FACT_SCHEMA,
        properties={
            "comment": "Funding rates of the same coin at Hyperliquid, Binance and Bybit, once for each day since the "
            f"first load. Join dim_coin on coin. {CREDIT}"
        },
    )
    con = duckdb.connect()
    sources = {"candles": CANDLES, "funding": FUNDING, "coins": COINS_RAW, "market": MARKET, "venues": VENUES}
    for name, ident in sources.items():
        con.register(name, ctx.sql(f"SELECT * FROM {_t(ident)}"))
    con.execute(f"CREATE TABLE facts AS {FACT_SQL}")
    con.execute(f"CREATE TABLE dim AS {DIM_SQL}")
    con.execute(f"CREATE TABLE snapshots AS {SNAPSHOT_SQL}")
    con.execute(f"CREATE TABLE venue_facts AS {VENUE_FACT_SQL}")
    facts = con.sql("SELECT * FROM facts ORDER BY coin, trade_date").to_arrow_table()
    n = con.execute("SELECT count(*) FROM candles").fetchall()[0][0]
    lost = con.execute("SELECT count(*) FROM facts ANTI JOIN dim USING (coin)").fetchall()[0][0]
    checks = [
        ctx.quality(FACT, "one row for each checked day", facts.num_rows == n > 0, facts.num_rows, n),
        ctx.quality(FACT, "every coin is in dim_coin", lost == 0, lost, 0),
    ]
    for ident, name in ((SNAPSHOT, "snapshots"), (VENUE_FACT, "venue_facts")):
        lost = con.execute(f"SELECT count(*) FROM {name} ANTI JOIN dim USING (coin)").fetchall()[0][0]
        checks.append(ctx.quality(ident, "every coin is in dim_coin", lost == 0, lost, 0))
    if not all(checks):
        raise DataQualityError("the facts and the coins do not fit together")
    validate(ctx, FACT, FACT_CONTRACT, facts)
    coins = con.sql("SELECT * FROM dim ORDER BY coin").to_arrow_table()
    # Only after every check: a run that fails leaves Gold as it was. The dimension goes first, so that no fact is
    # without its coin in between.
    dim.overwrite(conform(coins, dim), snapshot_properties={"olh.run_id": ctx.run_id})
    fact.overwrite(conform(facts, fact), snapshot_properties={"olh.run_id": ctx.run_id})
    for tbl, name in ((snapshot, "snapshots"), (venue, "venue_facts")):
        rows = con.sql(f"SELECT * FROM {name}").to_arrow_table()
        tbl.overwrite(conform(rows, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage(list(sources.values()), [DIM_COIN, FACT, SNAPSHOT, VENUE_FACT])
    return StepOutcome(
        rows_in=n,
        rows_out=facts.num_rows,
        snapshot_id=ctx.catalog.load_table(FACT).current_snapshot().snapshot_id,
        message=f"{coins.num_rows} coins",
    )


pipeline = Pipeline(
    name="crypto_medallion",
    title="Crypto: Bronze → Silver → Gold",
    description="Loads daily prices and hourly funding rates of the most traded perpetual futures on Hyperliquid, "
    "with the open interest of every coin and its funding rate at Binance and Bybit, and builds a coin dimension and "
    "daily fact tables in Gold. It only reads public data: no key, no wallet, no orders.",
    domain="crypto",
    example="Which coins had the highest funding rate in the last week?",
    refresh=Refresh("20 0 * * *", params={"days": 90}),
    headlines=(
        Headline("Price of Bitcoin", "gld_crypto.fct_coin_day", "close", "trade_date", "USD", "coin = 'BTC'"),
        Headline("Price of Ether", "gld_crypto.fct_coin_day", "close", "trade_date", "USD", "coin = 'ETH'"),
    ),
    joins=(
        Join(FACT, DIM_COIN, "coin"),
        Join(SNAPSHOT, DIM_COIN, "coin"),
        Join(VENUE_FACT, DIM_COIN, "coin"),
    ),
    topics=(
        "crypto",
        "cryptocurrency",
        "bitcoin",
        "btc",
        "ethereum",
        "eth",
        "solana",
        "coin",
        "funding rate",
        "perpetual",
        "open interest",
        "binance",
        "bybit",
        "hyperliquid",
    ),
    params=[
        Param("coins", "string", "", "Names of coins, with commas: BTC,ETH. Empty: the most traded"),
        Param("top", "integer", 10, "How many of the most traded coins, when none are named"),
        Param("days", "integer", 90, "How many days to load, up to the last one"),
        Param("end_date", "date", None, "Last day to load. Empty: yesterday"),
    ],
    steps=[
        Step("ingest", "Download prices and funding rates and append them", ingest, [SOURCE], list(RAW)),
        Step("refine_candles", "Check each day", refine_candles, [CANDLES_RAW], [CANDLES, REJECTS]),
        Step("refine_funding", "Check each funding rate", refine_funding, [FUNDING_RAW], [FUNDING, REJECTS]),
        Step(
            "refine_market",
            "Check open interest and the funding rates of other exchanges",
            refine_market,
            [COINS_RAW, VENUES_RAW],
            [MARKET, VENUES, REJECTS],
        ),
        Step(
            "build_gold",
            "Build the coin dimension and the daily facts",
            build_gold,
            [CANDLES, FUNDING, COINS_RAW, MARKET, VENUES],
            [DIM_COIN, FACT, SNAPSHOT, VENUE_FACT],
        ),
    ],
    validate=_check,
)
