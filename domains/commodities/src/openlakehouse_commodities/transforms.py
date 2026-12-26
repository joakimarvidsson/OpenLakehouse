"""The SQL of the commodities pipeline, for DuckDB. Kept apart from the steps, so that tests can run it alone."""

from __future__ import annotations

# "…", or three dots, stands for a month without a price. That is no mistake, so such a row is neither kept nor
# set aside.
SILVER_SQL = """
WITH typed AS (
    SELECT s.commodity, b.series, b.month AS raw_month, b.price AS raw_price,
           try_cast(try_strptime(b.month, '%YM%m') AS DATE) AS month, try_cast(b.price AS DOUBLE) AS price,
           b._batch_id, b._ingested_at
    FROM batch b JOIN series s USING (series)
    WHERE b.price IS NOT NULL AND b.price NOT IN ('…', '...')
)
SELECT *, CASE
    WHEN month IS NULL THEN 'missing month'
    WHEN NOT coalesce(isfinite(price), false) THEN 'not a number'
    WHEN price <= 0 THEN 'non-positive price'
    WHEN count(*) OVER (PARTITION BY commodity, month) > 1 THEN 'two prices for a month'
END AS reason FROM typed
"""

# lag() would take the month before in the table, and a series can have gaps. So months are joined by date.
FACT_SQL = """
WITH base AS (
    SELECT commodity, avg(price) AS price FROM prices WHERE year(month) = 2010 GROUP BY commodity
)
SELECT p.commodity, p.month, p.price, p.price / m.price - 1 AS change_1m, p.price / y.price - 1 AS change_12m,
       100 * p.price / b.price AS index_2010
FROM prices p
LEFT JOIN prices m ON m.commodity = p.commodity AND m.month = p.month - INTERVAL 1 MONTH
LEFT JOIN prices y ON y.commodity = p.commodity AND y.month = p.month - INTERVAL 1 YEAR
LEFT JOIN base b ON b.commodity = p.commodity
ORDER BY p.commodity, p.month
"""

DIM_SQL = """
SELECT s.commodity, s.series AS commodity_name, s.commodity_group, s.unit, s.description, s.futures_market_code,
       min(p.month) AS first_month, max(p.month) AS last_month, count(p.month) AS months
FROM series s LEFT JOIN prices p USING (commodity)
GROUP BY ALL ORDER BY s.commodity
"""
