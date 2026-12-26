"""The SQL of the central banks pipeline, for DuckDB. Kept apart from the steps, so that tests can run it alone."""

from __future__ import annotations

from .countries import EURO_AREA

# A day without a value, such as a Sunday, is delivered as NaN with the status M. That is no mistake, so it is left out.
SILVER_SQL = """
SELECT CASE WHEN b.dataset = 'policy_rates' AND b.frequency LIKE 'D:%' THEN 'policy_rate_day'
            WHEN b.dataset = 'policy_rates' AND b.frequency LIKE 'M:%' THEN 'policy_rate_month'
            WHEN b.unit LIKE '628:%' THEN 'price_index'
            WHEN b.unit LIKE '771:%' THEN 'inflation' END AS item,
       c.iso3 AS country_code,
       CASE WHEN b.frequency LIKE 'D:%' THEN try_strptime(b.period, '%Y-%m-%d')::DATE
            ELSE try_strptime(b.period, '%Y-%m')::DATE END AS period_start,
       try_cast(b.value AS DOUBLE) AS value,
       b.dataset, b.area, b.period, b.value AS raw_value, b._batch_id, b._ingested_at,
       CASE
           WHEN item IS NULL THEN 'unknown unit'
           WHEN c.iso3 IS NULL THEN 'unknown country'
           WHEN period_start IS NULL THEN 'unreadable period'
           WHEN NOT coalesce(isfinite(try_cast(b.value AS DOUBLE)), false) THEN 'not a number'
           WHEN item LIKE 'policy%' AND try_cast(b.value AS DOUBLE) NOT BETWEEN -10 AND 1e6 THEN 'impossible rate'
           WHEN item = 'price_index' AND try_cast(b.value AS DOUBLE) <= 0 THEN 'impossible index'
           WHEN item = 'inflation' AND try_cast(b.value AS DOUBLE) NOT BETWEEN -100 AND 1e11 THEN 'impossible inflation'
       END AS reason
FROM batch b LEFT JOIN countries c ON c.iso2 = split_part(b.area, ':', 1)
WHERE NOT (coalesce(b.status, '') LIKE 'M:%' AND coalesce(b.value, 'NaN') = 'NaN')
"""

AREAS_SQL = f"""
SELECT s.country_code, trim(split_part(any_value(s.area), ':', 2)) AS country_name,
       split_part(any_value(s.area), ':', 1) AS iso2, s.country_code = '{EURO_AREA}' AS is_group,
       any_value(n.central_bank) AS central_bank, any_value(n.compilation) AS rate_description,
       any_value(s._batch_id) AS _batch_id, max(s._ingested_at) AS _ingested_at
FROM sorted s LEFT JOIN notes n ON n.area = s.area WHERE s.reason IS NULL GROUP BY s.country_code
"""

DIM_COUNTRY_SQL = f"""
WITH spans AS (
    SELECT country_code,
           min(period_start) FILTER (item = 'policy_rate_day') AS first_rate_day,
           max(period_start) FILTER (item = 'policy_rate_day') AS last_rate_day,
           min(period_start) FILTER (item = 'inflation') AS first_inflation_month,
           max(period_start) FILTER (item = 'inflation') AS last_inflation_month
    FROM observations GROUP BY 1
)
SELECT a.country_code, a.country_name, a.iso2, a.is_group, e.euro_since,
       CASE WHEN e.euro_since <= current_date THEN '{EURO_AREA}'
            WHEN s.first_rate_day IS NOT NULL THEN a.country_code END AS rate_country_code,
       a.central_bank, a.rate_description, s.* EXCLUDE (country_code)
FROM areas a JOIN spans s USING (country_code) LEFT JOIN euro e USING (country_code)
"""

# The first rate that is known is not a change.
CHANGE_SQL = """
WITH days AS (
    SELECT country_code, period_start AS changed_on, value AS rate_pct, lag(value) OVER w AS previous_rate_pct
    FROM observations WHERE item = 'policy_rate_day' WINDOW w AS (PARTITION BY country_code ORDER BY period_start)
)
SELECT country_code, changed_on, rate_pct, previous_rate_pct, round(rate_pct - previous_rate_pct, 4) AS change_points,
       CASE WHEN rate_pct > previous_rate_pct THEN 'raise' ELSE 'cut' END AS direction,
       changed_on - lag(changed_on) OVER (PARTITION BY country_code ORDER BY changed_on) AS days_since_change
FROM days WHERE rate_pct <> previous_rate_pct
"""

# Countries with the euro have the rate of the euro area from the month they joined.
MONTH_SQL = f"""
WITH own AS (
    SELECT country_code, date_trunc('month', period_start)::DATE AS month, arg_max(value, period_start) AS rate
    FROM observations WHERE item = 'policy_rate_day' GROUP BY 1, 2
),
rates AS (
    SELECT o.country_code, o.month, o.rate, false AS is_euro_rate
    FROM own o LEFT JOIN euro e USING (country_code) WHERE e.euro_since IS NULL OR o.month < e.euro_since
    UNION ALL
    SELECT e.country_code, o.month, o.rate, true FROM own o, euro e
    WHERE o.country_code = '{EURO_AREA}' AND o.month >= e.euro_since
      AND e.country_code IN (SELECT country_code FROM areas)
),
prices AS (
    SELECT country_code, period_start AS month, max(value) FILTER (item = 'inflation') AS inflation,
           max(value) FILTER (item = 'price_index') AS price_index
    FROM observations WHERE item IN ('inflation', 'price_index') GROUP BY 1, 2
),
both_ AS (
    SELECT country_code, month, r.rate, r.is_euro_rate, p.inflation, p.price_index
    FROM rates r FULL JOIN prices p USING (country_code, month)
)
SELECT b.country_code, b.month, b.rate AS policy_rate_pct, b.is_euro_rate,
       round(b.rate - y.rate, 4) AS rate_change_1y_points, round(b.inflation, 4) AS inflation_pct,
       round(b.rate - b.inflation, 4) AS real_rate_pct, b.price_index AS price_index_2010
FROM both_ b LEFT JOIN both_ y ON y.country_code = b.country_code AND y.month = b.month - INTERVAL 1 YEAR
"""

# Two figures of the BIS that have to agree with what we calculate: its own rate of each month with the last day of the
# month, and its inflation with the change of its own index.
CHECKS_SQL = """
WITH last_day AS (
    SELECT country_code, date_trunc('month', period_start)::DATE AS month, arg_max(value, period_start) AS rate
    FROM observations WHERE item = 'policy_rate_day' GROUP BY 1, 2
),
rates AS (
    SELECT count(*) AS n, count_if(NOT coalesce(abs(o.value - d.rate) < 0.001, false)) AS off
    FROM observations o LEFT JOIN last_day d ON d.country_code = o.country_code AND d.month = o.period_start
    WHERE o.item = 'policy_rate_month'
),
prices AS (
    SELECT count(*) AS n, count_if(abs(i.value - 100 * (a.value / b.value - 1)) > 0.05 + 0.01 * abs(i.value)) AS off
    FROM observations i
    JOIN observations a ON a.item = 'price_index' AND a.country_code = i.country_code
         AND a.period_start = i.period_start
    JOIN observations b ON b.item = 'price_index' AND b.country_code = i.country_code
         AND b.period_start = i.period_start - INTERVAL 1 YEAR
    WHERE i.item = 'inflation'
)
SELECT rates.n, rates.off, prices.n, prices.off FROM rates, prices
"""
