"""The SQL of the crypto pipeline, for DuckDB. Kept apart from the steps, so that tests can run it alone."""

from __future__ import annotations

# Before the exchange opened, and on days without a trade, it fills candles with prices from elsewhere.
NO_TRADES = "no trades"

CANDLES_SQL = f"""
WITH newest AS (
    SELECT *, row_number() OVER (PARTITION BY coin, opened_ms ORDER BY _ingested_at DESC) AS rn FROM batch
), typed AS (
    SELECT coin, opened_ms, CAST(epoch_ms(try_cast(opened_ms AS BIGINT)) AS DATE) AS trade_date,
           try_cast(open AS DOUBLE) AS open, try_cast(high AS DOUBLE) AS high, try_cast(low AS DOUBLE) AS low,
           try_cast(close AS DOUBLE) AS close, try_cast(volume AS DOUBLE) AS volume,
           try_cast(trades AS BIGINT) AS trades, _batch_id, _ingested_at
    FROM newest WHERE rn = 1
)
SELECT *, CASE
    WHEN trade_date IS NULL THEN 'missing day'
    WHEN NOT coalesce(isfinite(open) AND isfinite(high) AND isfinite(low) AND isfinite(close), false)
        THEN 'not a number'
    WHEN least(open, high, low, close) <= 0 THEN 'non-positive price'
    WHEN high < greatest(open, low, close) OR low > least(open, close) THEN 'high or low does not fit'
    WHEN NOT coalesce(volume >= 0 AND trades >= 0, false) THEN 'missing volume'
    WHEN trades = 0 THEN '{NO_TRADES}'
END AS reason FROM typed
"""

# The exchange limits the funding rate to 4% an hour.
FUNDING_SQL = """
WITH typed AS (
    SELECT coin, time_ms, date_trunc('hour', epoch_ms(try_cast(time_ms AS BIGINT))) AS hour,
           try_cast(funding_rate AS DOUBLE) AS funding_rate, try_cast(premium AS DOUBLE) AS premium,
           _batch_id, _ingested_at
    FROM batch
), newest AS (
    SELECT *, row_number() OVER (PARTITION BY coin, coalesce(hour::VARCHAR, time_ms) ORDER BY _ingested_at DESC) AS rn
    FROM typed
)
SELECT * EXCLUDE (rn), CASE
    WHEN hour IS NULL THEN 'missing hour'
    WHEN NOT coalesce(isfinite(funding_rate), false) THEN 'not a number'
    WHEN abs(funding_rate) > 0.0401 THEN 'more than the exchange allows'
END AS reason FROM newest WHERE rn = 1
"""

# What the exchange says about now has no time of its own, so the time of loading counts. The last load of a day wins.
# Rows from before ADR-0152 have no open interest. A source that stops to deliver it fails earlier, in ``source.py``.
MARKET_SQL = """
WITH typed AS (
    SELECT coin, CAST(timezone('UTC', _ingested_at) AS DATE) AS snapshot_date, _ingested_at AS snapshot_at,
           CAST(epoch_ms(_ingested_at) AS VARCHAR) AS time_ms, try_cast(open_interest AS DOUBLE) AS open_interest,
           try_cast(mark_price AS DOUBLE) AS mark_price, try_cast(oracle_price AS DOUBLE) AS oracle_price,
           try_cast(volume_usd_24h AS DOUBLE) AS volume_usd_24h, try_cast(funding_rate AS DOUBLE) AS funding_rate,
           _batch_id, _ingested_at
    FROM batch WHERE delisted IS DISTINCT FROM 'true' AND open_interest IS NOT NULL
), newest AS (
    SELECT *, row_number() OVER (PARTITION BY coin, snapshot_date ORDER BY _ingested_at DESC) AS rn FROM typed
)
SELECT * EXCLUDE (rn), CASE
    WHEN coin IS NULL THEN 'missing coin'
    WHEN NOT coalesce(isfinite(open_interest) AND isfinite(mark_price), false) THEN 'not a number'
    WHEN mark_price <= 0 THEN 'non-positive price'
    WHEN open_interest < 0 OR volume_usd_24h < 0 THEN 'below zero'
END AS reason FROM newest WHERE rn = 1
"""

# The other exchanges limit a rate to a few percent for each payment. More than 10% is a mistake.
VENUE_SQL = """
WITH typed AS (
    SELECT coin, CASE venue WHEN 'HlPerp' THEN 'Hyperliquid' WHEN 'BinPerp' THEN 'Binance'
           WHEN 'BybitPerp' THEN 'Bybit' ELSE venue END AS venue,
           CAST(timezone('UTC', _ingested_at) AS DATE) AS snapshot_date, _ingested_at AS snapshot_at,
           CAST(epoch_ms(_ingested_at) AS VARCHAR) AS time_ms, try_cast(funding_rate AS DOUBLE) AS funding_rate,
           interval_hours AS hours_raw, try_cast(interval_hours AS INTEGER) AS interval_hours, _batch_id, _ingested_at
    FROM batch
), newest AS (
    SELECT *, row_number() OVER (PARTITION BY coin, venue, snapshot_date ORDER BY _ingested_at DESC) AS rn FROM typed
)
SELECT * EXCLUDE (rn, hours_raw), CASE
    WHEN coin IS NULL OR venue IS NULL THEN 'missing coin or exchange'
    WHEN NOT coalesce(isfinite(funding_rate), false) THEN 'not a number'
    WHEN abs(funding_rate) > 0.1 THEN 'more than an exchange allows'
    WHEN hours_raw IS NOT NULL AND NOT coalesce(interval_hours BETWEEN 1 AND 24, false) THEN 'unknown interval'
END AS reason FROM newest WHERE rn = 1
"""

SNAPSHOT_SQL = """
SELECT coin, snapshot_date, snapshot_at, mark_price, oracle_price, open_interest,
       open_interest * mark_price AS open_interest_usd,
       CASE WHEN lag(snapshot_date) OVER w = snapshot_date - 1 AND lag(open_interest) OVER w > 0
            THEN open_interest / lag(open_interest) OVER w - 1 END AS open_interest_change_1d,
       volume_usd_24h, funding_rate * 24 * 365 AS funding_rate_yearly
FROM market WINDOW w AS (PARTITION BY coin ORDER BY snapshot_date)
ORDER BY coin, snapshot_date
"""

# The exchanges pay every hour, every 4 or every 8 hours, so only the yearly rate can be compared.
VENUE_FACT_SQL = """
SELECT coin, venue, snapshot_date, funding_rate, interval_hours,
       funding_rate * 24 * 365 / interval_hours AS funding_rate_yearly
FROM venues ORDER BY coin, venue, snapshot_date
"""

FACT_SQL = """
WITH paid AS (
    SELECT coin, CAST(hour AS DATE) AS trade_date, sum(funding_rate) AS funding_rate, count(*) AS funding_hours,
           avg(funding_rate) * 24 * 365 AS funding_rate_yearly
    FROM funding GROUP BY ALL
), changes AS (
    SELECT *, CASE WHEN lag(trade_date) OVER w = trade_date - 1 THEN close / lag(close) OVER w - 1 END AS return_1d
    FROM candles WINDOW w AS (PARTITION BY coin ORDER BY trade_date)
), windows AS (
    SELECT *, stddev_samp(return_1d) OVER month AS sd, count(return_1d) OVER month AS n
    FROM changes
    WINDOW month AS (PARTITION BY coin ORDER BY trade_date RANGE BETWEEN INTERVAL 29 DAYS PRECEDING AND CURRENT ROW)
)
SELECT w.coin, w.trade_date, w.open, w.high, w.low, w.close, w.volume, w.volume * w.close AS volume_usd, w.trades,
       w.return_1d, CASE WHEN w.n >= 20 THEN w.sd * sqrt(365) END AS volatility_30d,
       p.funding_rate, p.funding_hours, p.funding_rate_yearly
FROM windows w LEFT JOIN paid p USING (coin, trade_date)
ORDER BY w.coin, w.trade_date
"""

# A coin whose name starts with a small k is traded in thousands: kPEPE is 1,000 PEPE.
DIM_SQL = """
WITH known AS (
    SELECT *, row_number() OVER (PARTITION BY coin ORDER BY _ingested_at DESC) AS rn FROM coins
), days AS (
    SELECT coin, min(trade_date) AS first_date, max(trade_date) AS last_date, count(*) AS trading_days,
           median(volume * close) AS typical_volume_usd
    FROM candles GROUP BY coin
)
SELECT k.coin, CASE WHEN regexp_full_match(k.coin, 'k[A-Z0-9]+') THEN 1000 ELSE 1 END AS units,
       k.delisted IS DISTINCT FROM 'true' AS is_listed, try_cast(k.max_leverage AS INTEGER) AS max_leverage,
       try_cast(k.size_decimals AS INTEGER) AS size_decimals, d.first_date, d.last_date,
       coalesce(d.trading_days, 0) AS trading_days, d.typical_volume_usd
FROM known k LEFT JOIN days d USING (coin) WHERE k.rn = 1 AND k.coin IS NOT NULL
ORDER BY k.coin
"""
