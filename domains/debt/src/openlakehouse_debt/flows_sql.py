"""SQL of the pipeline on the daily money of the US government (DuckDB)."""

from __future__ import annotations

# The name of a small line is in the description, and the main name is only "Other Deposits". Amounts are in millions.
LINE_SQL = """
WITH read AS (
    SELECT try_cast(record_date AS DATE) AS day, account_type, transaction_type AS direction,
           trim(regexp_replace(CASE WHEN transaction_catg IN ('Other Deposits', 'Other Withdrawals')
                AND coalesce(transaction_catg_desc, 'null') <> 'null' THEN transaction_catg_desc
                ELSE transaction_catg END, '\\s+', ' ', 'g')) AS item,
           try_cast(transaction_today_amt AS DOUBLE) * 1e6 AS usd
    FROM raw
)
SELECT *, account_type LIKE '%Total%' AS is_total FROM read WHERE item NOT LIKE 'Sub-Total%'
"""

# A line can be there for several accounts of the government
ITEM_DAY_SQL = """
SELECT day, direction, item, sum(usd) AS usd FROM lines WHERE NOT is_total GROUP BY ALL HAVING sum(usd) <> 0
"""

CHECK_SQL = """
SELECT (SELECT count(*) FROM lines WHERE day IS NULL OR usd IS NULL OR direction NOT IN ('Deposits', 'Withdrawals')),
       (SELECT count(*) FROM (
            SELECT day, direction, sum(usd) FILTER (is_total) AS total, sum(usd) FILTER (NOT is_total) AS added,
                   count(*) AS n
            FROM lines GROUP BY day, direction
            HAVING count(*) FILTER (is_total) > 0 AND abs(total - coalesce(added, 0)) > (n + 1) * 5e5)),
       (SELECT count(*) FROM (SELECT day - lag(day) OVER (ORDER BY day) AS gap FROM lines GROUP BY day) WHERE gap > 7)
"""

DIM_SQL = """
SELECT row_number() OVER (ORDER BY direction, item)::INTEGER AS item_id, item, direction, theme, is_financing,
       min(day) AS first_day, max(day) AS last_day, sum(usd) AS total_usd
FROM flow GROUP BY item, direction, theme, is_financing ORDER BY item_id
"""

ITEM_FACT_SQL = """
SELECT day, item_id, f.direction, f.theme, f.item, f.is_financing, usd
FROM flow f JOIN dim_item USING (direction, item) ORDER BY day, item_id
"""

DAY_FACT_SQL = """
WITH d AS (
    SELECT day, coalesce(sum(usd) FILTER (NOT is_financing AND direction = 'Deposits'), 0) AS income_usd,
           coalesce(sum(usd) FILTER (NOT is_financing AND direction = 'Withdrawals'), 0) AS spending_usd,
           coalesce(sum(usd) FILTER (theme = 'Customs duties'), 0) AS customs_usd,
           coalesce(sum(usd) FILTER (theme = 'Customs refunds and border agency'), 0) AS customs_paid_out_usd,
           coalesce(sum(usd) FILTER (theme = 'Interest on the debt'), 0) AS interest_usd
    FROM flow GROUP BY day
), y AS (
    SELECT *, count(*) OVER w AS days, sum(income_usd) OVER w AS i, sum(spending_usd) OVER w AS s,
           sum(customs_usd) OVER w AS c, sum(customs_paid_out_usd) OVER w AS b, sum(interest_usd) OVER w AS r,
           min(day) OVER () AS first
    FROM d WINDOW w AS (ORDER BY day RANGE BETWEEN INTERVAL 1 YEAR - INTERVAL 1 DAY PRECEDING AND CURRENT ROW)
)
SELECT day, year(day + INTERVAL 3 MONTH)::INTEGER AS fiscal_year, income_usd, spending_usd,
       income_usd - spending_usd AS balance_usd, customs_usd, interest_usd,
       CASE WHEN days >= 240 THEN i END AS income_12m_usd, CASE WHEN days >= 240 THEN s END AS spending_12m_usd,
       CASE WHEN days >= 240 THEN i - s END AS balance_12m_usd, CASE WHEN days >= 240 THEN c END AS customs_12m_usd,
       CASE WHEN days >= 240 THEN r END AS interest_12m_usd, customs_paid_out_usd,
       CASE WHEN days >= 240 THEN b END AS customs_paid_out_12m_usd
FROM y ORDER BY day
"""

# The same days a year before, so that a month that is not over is compared with the part of the other month
MONTH_FACT_SQL = """
WITH last AS (SELECT max(day) AS newest FROM flow),
m AS (
    SELECT date_trunc('month', day)::DATE AS month, direction, theme, is_financing, sum(usd) AS usd,
           sum(usd) FILTER (day <= newest - INTERVAL 1 YEAR OR date_trunc('month', day)
               <> date_trunc('month', newest - INTERVAL 1 YEAR)) AS same_days_usd
    FROM flow, last GROUP BY ALL
), months AS (SELECT DISTINCT month FROM m), themes AS (SELECT DISTINCT direction, theme, is_financing FROM m),
f AS (
    SELECT month, direction, theme, is_financing, coalesce(usd, 0) AS usd, coalesce(same_days_usd, 0) AS same_days_usd
    FROM months CROSS JOIN themes LEFT JOIN m USING (month, direction, theme, is_financing)
)
SELECT f.month, f.direction, f.theme, f.is_financing, f.usd, b.same_days_usd AS year_before_usd,
       CASE WHEN b.same_days_usd > 0 THEN round(100 * (f.usd / b.same_days_usd - 1), 1) END AS change_1y_pct,
       CASE WHEN count(*) OVER w = 12 THEN sum(f.usd) OVER w END AS last_12m_usd,
       f.month < date_trunc('month', newest) OR newest >= last_day(newest) - 3 AS is_complete
FROM f CROSS JOIN last LEFT JOIN f b ON b.month = f.month - INTERVAL 1 YEAR AND b.direction = f.direction
     AND b.theme = f.theme
WINDOW w AS (PARTITION BY f.direction, f.theme ORDER BY f.month RANGE BETWEEN INTERVAL 11 MONTH PRECEDING
             AND CURRENT ROW)
ORDER BY f.month, f.direction, f.theme
"""

YEAR_FACT_SQL = """
WITH d AS (SELECT *, year(day + INTERVAL 3 MONTH)::INTEGER AS fiscal_year FROM flow),
last AS (SELECT max(day) AS newest, max(fiscal_year) AS year, min(fiscal_year) AS first FROM d),
y AS (
    SELECT fiscal_year, direction, theme, is_financing, sum(usd) AS usd,
           sum(usd) FILTER (fiscal_year <> year - 1 OR day <= newest - INTERVAL 1 YEAR) AS same_days_usd
    FROM d, last GROUP BY ALL
)
SELECT y.fiscal_year, y.direction, y.theme, y.is_financing, y.usd,
       round(100 * y.usd / sum(y.usd) FILTER (NOT y.is_financing) OVER (PARTITION BY y.fiscal_year, y.direction), 2)
           * CASE WHEN y.is_financing THEN NULL ELSE 1 END AS share_pct,
       b.same_days_usd AS year_before_usd,
       CASE WHEN b.same_days_usd > 0 THEN round(100 * (y.usd / b.same_days_usd - 1), 1) END AS change_1y_pct,
       y.fiscal_year < year OR newest >= make_date(year, 9, 28) AS is_complete
FROM y CROSS JOIN last LEFT JOIN y b ON b.fiscal_year = y.fiscal_year - 1 AND b.direction = y.direction
     AND b.theme = y.theme
ORDER BY y.fiscal_year, y.direction, y.theme
"""
