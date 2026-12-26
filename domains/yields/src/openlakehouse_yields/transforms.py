"""The SQL of the yields pipeline, for DuckDB. Kept apart from the steps, so that tests can run it alone."""

from __future__ import annotations

# The Treasury writes "3 Mo", "1.5 Month", "10 Yr" and "10 YR". A new one, such as "15 Yr", needs no change here. A day
# without any rate is a holiday, and an empty cell is a bond that was not sold at the time, so neither is a mistake.
SILVER_SQL = r"""
WITH newest AS (
    SELECT * FROM batch
    QUALIFY row_number() OVER (PARTITION BY curve, rate_date, maturity ORDER BY _ingested_at DESC) = 1
), parsed AS (
    SELECT *, try_strptime(rate_date, '%m/%d/%Y')::DATE AS day, try_cast(rate AS DOUBLE) AS pct,
           try_cast(regexp_extract(maturity, '^([0-9.]+) (Mo|Month|Yr|YR)$', 1) AS DOUBLE)
               * CASE WHEN maturity ILIKE '% yr' THEN 12 ELSE 1 END AS months
    FROM newest WHERE rate IS NOT NULL
)
SELECT curve || '_' || CASE WHEN months >= 12 THEN format('{:g}y', months / 12) ELSE format('{:g}m', months) END
           AS maturity_key,
       day AS rate_date, curve, months, pct AS rate_pct,
       rate_date AS raw_date, maturity AS raw_maturity, rate AS raw_rate,
       _batch_id, _ingested_at,
       CASE
           WHEN day IS NULL THEN 'unreadable date'
           WHEN months IS NULL OR months <= 0 THEN 'unknown maturity'
           WHEN pct IS NULL OR NOT isfinite(pct) THEN 'not a number'
           WHEN pct NOT BETWEEN -10 AND 30 THEN 'impossible rate'
       END AS reason
FROM parsed
"""

DIM_SQL = """
SELECT maturity_key, any_value(curve) AS curve, any_value(months) AS months,
       CASE WHEN any_value(months) >= 12 THEN format('{:g} year', any_value(months) / 12)
            ELSE format('{:g} month', any_value(months)) END
           || CASE WHEN any_value(months) IN (1, 12) THEN '' ELSE 's' END AS maturity,
       CASE WHEN any_value(curve) = 'real' THEN 'Inflation-protected'
            WHEN any_value(months) <= 12 THEN 'Bill' WHEN any_value(months) <= 120 THEN 'Note' ELSE 'Bond' END AS kind,
       min(rate_date) AS first_date, max(rate_date) AS last_date, count(*) AS days
FROM rates GROUP BY maturity_key
"""

# 100 basis points are one percentage point. The change in a year is to the last rate that is a year old, or up to a
# week older. The day before can be some days back, over a weekend or a holiday, but not in a gap of years.
FACT_SQL = """
WITH ordered AS (
    SELECT maturity_key, rate_date, rate_pct, lag(rate_pct) OVER w AS before_pct, lag(rate_date) OVER w AS before
    FROM rates WINDOW w AS (PARTITION BY maturity_key ORDER BY rate_date)
)
SELECT o.maturity_key, o.rate_date, o.rate_pct,
       CASE WHEN o.rate_date - o.before <= 7 THEN round(100 * (o.rate_pct - o.before_pct), 1) END AS change_1d_bp,
       CASE WHEN (o.rate_date - INTERVAL 1 YEAR)::DATE - y.rate_date <= 7
            THEN round(100 * (o.rate_pct - y.rate_pct), 1) END AS change_1y_bp
FROM ordered o ASOF LEFT JOIN rates y
  ON y.maturity_key = o.maturity_key AND (o.rate_date - INTERVAL 1 YEAR)::DATE >= y.rate_date
"""

CURVE_SQL = """
WITH wide AS (
    SELECT rate_date,
           max(rate_pct) FILTER (maturity_key = 'nominal_3m') AS rate_3m,
           max(rate_pct) FILTER (maturity_key = 'nominal_2y') AS rate_2y,
           max(rate_pct) FILTER (maturity_key = 'nominal_5y') AS rate_5y,
           max(rate_pct) FILTER (maturity_key = 'nominal_10y') AS rate_10y,
           max(rate_pct) FILTER (maturity_key = 'nominal_30y') AS rate_30y,
           max(rate_pct) FILTER (maturity_key = 'real_5y') AS real_5y,
           max(rate_pct) FILTER (maturity_key = 'real_10y') AS real_10y
    FROM rates GROUP BY rate_date
)
SELECT *, round(100 * (rate_10y - rate_2y), 1) AS spread_10y_2y_bp,
       round(100 * (rate_10y - rate_3m), 1) AS spread_10y_3m_bp,
       rate_10y < rate_2y AS is_inverted,
       round(rate_5y - real_5y, 2) AS expected_inflation_5y,
       round(rate_10y - real_10y, 2) AS expected_inflation_10y
FROM wide
"""
