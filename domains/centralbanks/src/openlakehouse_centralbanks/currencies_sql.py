"""The SQL of the currencies pipeline, for DuckDB. Kept apart from the steps, so that tests can run it alone."""

from __future__ import annotations

from .countries import EURO_AREA

# A month without a value is delivered as NaN with the status M. That is no mistake, so it is left out.
SILVER_SQL = """
SELECT CASE WHEN b.dataset = 'us_dollar' AND b.frequency LIKE 'M:%' AND b.collection LIKE 'A:%' THEN 'per_usd'
            WHEN b.dataset = 'us_dollar' AND b.frequency LIKE 'M:%' AND b.collection LIKE 'E:%' THEN 'per_usd_end'
            WHEN b.dataset = 'us_dollar' AND b.frequency LIKE 'A:%' AND b.collection LIKE 'A:%' THEN 'per_usd_year'
            WHEN b.dataset = 'us_dollar' AND b.frequency LIKE 'A:%' AND b.collection LIKE 'E:%' THEN 'per_usd_year_end'
            WHEN b.dataset = 'effective' AND b.kind LIKE 'N:%' THEN 'effective_index'
            WHEN b.dataset = 'effective' AND b.kind LIKE 'R:%' THEN 'real_index' END AS item,
       c.iso3 AS country_code,
       CASE WHEN b.frequency LIKE 'M:%' THEN try_strptime(b.period, '%Y-%m')::DATE
            WHEN b.frequency LIKE 'A:%' THEN try_strptime(b.period, '%Y')::DATE END AS period_start,
       try_cast(b.value AS DOUBLE) AS value,
       b.dataset, b.area, b.currency, b.period, b.value AS raw_value, b._batch_id, b._ingested_at,
       CASE
           WHEN item IS NULL THEN 'unknown kind'
           WHEN c.iso3 IS NULL THEN 'unknown country'
           WHEN period_start IS NULL THEN 'unreadable period'
           WHEN NOT coalesce(isfinite(try_cast(b.value AS DOUBLE)), false) THEN 'not a number'
           WHEN try_cast(b.value AS DOUBLE) <= 0 THEN 'impossible rate'
       END AS reason
FROM batch b LEFT JOIN countries c ON c.iso2 = split_part(b.area, ':', 1)
WHERE NOT (coalesce(b.status, '') LIKE 'M:%' AND coalesce(b.value, 'NaN') = 'NaN')
"""

# The effective rates name no currency, so it comes from the other file.
AREAS_SQL = """
SELECT country_code, trim(split_part(any_value(area), ':', 2)) AS country_name,
       split_part(any_value(area), ':', 1) AS iso2, country_code IN (SELECT country_code FROM groups) AS is_group,
       split_part(arg_max(currency, period_start), ':', 1) AS currency_code,
       trim(split_part(arg_max(currency, period_start), ':', 2)) AS currency_name,
       any_value(_batch_id) AS _batch_id, max(_ingested_at) AS _ingested_at
FROM sorted WHERE reason IS NULL GROUP BY country_code
"""

DIM_COUNTRY_SQL = """
SELECT country_code, country_name, iso2, is_group, currency_code, currency_name FROM areas
"""

# Many countries share a currency. The rate of the one that it is named after stands for it, such as DK for DKK, else of
# the one with the newest and longest history.
DIM_CURRENCY_SQL = f"""
WITH spans AS (
    SELECT country_code, min(period_start) AS first_month, max(period_start) AS last_month
    FROM observations WHERE item = 'per_usd' GROUP BY 1
),
ranked AS (
    SELECT a.*, s.first_month, s.last_month,
           count(*) FILTER (NOT a.is_group) OVER (PARTITION BY a.currency_code) AS countries,
           row_number() OVER (PARTITION BY a.currency_code ORDER BY
               a.country_code = '{EURO_AREA}' DESC, a.iso2 = left(a.currency_code, 2) DESC, s.last_month DESC,
               s.first_month, a.country_code) AS place
    FROM areas a JOIN spans s USING (country_code) WHERE a.currency_code IS NOT NULL
)
SELECT currency_code, currency_name, country_code, country_name, countries, first_month, last_month
FROM ranked WHERE place = 1
"""

# When a currency is worth more than five times as much from one month to the next, it got a new unit with fewer
# zeros. What it gained cannot be said across that.
CURRENCY_MONTH_SQL = """
WITH rates AS (
    SELECT c.currency_code, o.period_start AS month,
           max(o.value) FILTER (o.item = 'per_usd') AS per_usd,
           max(o.value) FILTER (o.item = 'per_usd_end') AS per_usd_end
    FROM observations o JOIN currencies c USING (country_code)
    WHERE o.item IN ('per_usd', 'per_usd_end') GROUP BY 1, 2
),
marked AS (
    SELECT *, coalesce(per_usd < 0.2 * lag(per_usd) OVER w, false)
              OR coalesce(per_usd_end < 0.2 * lag(per_usd_end) OVER w, false) AS is_new
    FROM rates WINDOW w AS (PARTITION BY currency_code ORDER BY month)
),
units AS (
    SELECT * EXCLUDE (is_new), sum(is_new::INT) OVER (PARTITION BY currency_code ORDER BY month) AS unit FROM marked
)
SELECT u.currency_code, u.month, last_day(u.month) AS month_end, u.per_usd, u.per_usd_end,
       round(100 * (m.per_usd / u.per_usd - 1), 2) AS change_1m_pct,
       round(100 * (y.per_usd / u.per_usd - 1), 2) AS change_1y_pct,
       round(100 * (f.per_usd / u.per_usd - 1), 2) AS change_5y_pct
FROM units u
LEFT JOIN units m ON m.currency_code = u.currency_code AND m.unit = u.unit AND m.month = u.month - INTERVAL 1 MONTH
LEFT JOIN units y ON y.currency_code = u.currency_code AND y.unit = u.unit AND y.month = u.month - INTERVAL 1 YEAR
LEFT JOIN units f ON f.currency_code = u.currency_code AND f.unit = u.unit AND f.month = u.month - INTERVAL 5 YEAR
"""

COUNTRY_MONTH_SQL = """
WITH rates AS (
    SELECT country_code, period_start AS month,
           max(value) FILTER (item = 'effective_index') AS effective_index,
           max(value) FILTER (item = 'real_index') AS real_index
    FROM observations WHERE item IN ('effective_index', 'real_index') GROUP BY 1, 2
),
long AS (
    SELECT *, avg(real_index) OVER w AS usual, count(real_index) OVER w AS n
    FROM rates WINDOW w AS (PARTITION BY country_code ORDER BY month ROWS BETWEEN 119 PRECEDING AND CURRENT ROW)
)
SELECT r.country_code, r.month, last_day(r.month) AS month_end, r.effective_index,
       round(100 * (r.effective_index / y.effective_index - 1), 2) AS effective_change_1y_pct, r.real_index,
       round(100 * (r.real_index / y.real_index - 1), 2) AS real_change_1y_pct,
       CASE WHEN r.n = 120 THEN round(100 * (r.real_index / r.usual - 1), 1) END AS real_vs_10y_pct
FROM long r LEFT JOIN long y ON y.country_code = r.country_code AND y.month = r.month - INTERVAL 1 YEAR
"""

# The BIS gives a rate for each year too. It has to be the average of the twelve months.
CHECKS_SQL = """
WITH months AS (
    SELECT country_code, date_trunc('year', period_start)::DATE AS year, avg(value) AS value
    FROM observations WHERE item = 'per_usd' GROUP BY 1, 2 HAVING count(*) = 12
),
both_ AS (
    SELECT m.value AS mine, o.value AS theirs FROM months m
    JOIN observations o ON o.item = 'per_usd_year' AND o.country_code = m.country_code AND o.period_start = m.year
)
SELECT (SELECT count(*) FROM observations), count(*), count_if(abs(mine / theirs - 1) > 0.02) FROM both_
"""
